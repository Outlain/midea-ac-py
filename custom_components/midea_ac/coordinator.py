"""Device update coordination for Midea Smart AC."""

import datetime
import logging
from asyncio import Lock, timeout
from typing import Generic

from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import (CoordinatorEntity,
                                                      DataUpdateCoordinator)

from .const import DOMAIN, UPDATE_INTERVAL, MideaDevice
from .device_proxy import MideaDeviceProxy
from .probe import FollowMeProbe
from .room_sensor import RoomSensor

_LOGGER = logging.getLogger(__name__)


class MideaDeviceUpdateCoordinator(DataUpdateCoordinator, Generic[MideaDevice]):
    """Device update coordinator for Midea Smart AC."""

    def __init__(self, hass: HomeAssistant, device: MideaDevice,
                 update_interval: int = UPDATE_INTERVAL) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=datetime.timedelta(seconds=update_interval),
            request_refresh_debouncer=Debouncer(
                hass,
                _LOGGER,
                cooldown=1,
                immediate=True,
            )
        )

        self._lock = Lock()
        self._proxy: MideaDeviceProxy[MideaDevice] = MideaDeviceProxy(device)
        self.room: RoomSensor | None = None
        self.probe: FollowMeProbe | None = None
        self._energy_sensors = 0
        self._group1_entities = 0
        self._group2_entities = 0
        self._group5_entities = 0
        self._group7_entities = 0
        self._group11_entities = 0

    async def _async_update_data(self) -> None:
        """Update the device data."""
        async with self._lock:
            await self._proxy.refresh()
            if self.probe and self.probe.running:
                self.probe.check_poll()
                return
            if self.room and not self._proxy.has_pending_changes:
                await self.room.update(datetime.datetime.now(datetime.UTC))

    def configure_room_sensor(self, device, options) -> None:
        """Use the existing poll cycle, including after a config entry reload."""
        self.room = RoomSensor(self.hass, device, options,
                               datetime.datetime.now(datetime.UTC))
        self.probe = FollowMeProbe(self, device, options)

    async def test_room_sensor(self, *, standard: bool = False) -> bool:
        """Send just one fresh sample, with no background timer."""
        async with self._lock:
            if self.room is None or self.room.automatic or (self.probe and self.probe.running):
                return False
            await self._proxy.refresh()
            if self._proxy.has_pending_changes or (self.probe and self.probe.running):
                return False
            sent = await self.room.update(
                datetime.datetime.now(datetime.UTC), test=True, standard=standard)
        self.async_set_updated_data(None)
        return sent

    async def release_room_sensor(self) -> None:
        """Stop a session this controller started when unloaded or disabled."""
        if self.probe:
            await self.probe.stop()
        async with self._lock:
            room, self.room = self.room, None
            if not room or not room.owns_follow_me:
                return
            try:
                async with timeout(8):
                    await self._proxy.refresh()
                    if not self._proxy.has_pending_changes:
                        await room.release()
            except Exception as err:
                _LOGGER.warning(
                    "Leaving Follow Me to time out (%s)", type(err).__name__)

    async def send_follow_me_temperature(self, temperature: float) -> None:
        """Serialize the existing direct action with polling and room reports."""
        if self.probe:
            self.probe.interrupt()
        async with self._lock:
            await self._proxy.send_follow_me_temperature(temperature)

    async def run_device_action(self, method) -> None:
        """Keep direct device controls on the same LAN lock as temperature reports."""
        if self.probe:
            self.probe.interrupt()
        async with self._lock:
            await method()

    async def apply(self) -> None:
        """Apply changes to the device and update HA state."""
        if self.probe:
            self.probe.interrupt()
        self.async_set_updated_data(None)

        async with self._lock:
            await self._proxy.apply()

        await self.async_request_refresh()

    @property
    def device(self) -> MideaDeviceProxy[MideaDevice]:
        """Return the device proxy."""
        return self._proxy

    def register_energy_sensor(self) -> None:
        """Record that an energy sensor is active."""

        if not hasattr(self._proxy, "enable_energy_usage_requests"):
            raise TypeError("Device does not support energy sensors.")

        self._energy_sensors += 1

        # Enable requests
        self._proxy.set_direct("enable_energy_usage_requests", True)

    def unregister_energy_sensor(self) -> None:
        """Record that an energy sensor is inactive."""

        if not hasattr(self._proxy, "enable_energy_usage_requests"):
            raise TypeError("Device does not support energy sensors.")

        self._energy_sensors -= 1

        # Disable requests if last sensor
        self._proxy.set_direct(
            "enable_energy_usage_requests", self._energy_sensors > 0)

    def register_group1_entity(self) -> None:
        """Record that a group1 data entity is active."""
        if not hasattr(self._proxy, "enable_group1_data_requests"):
            raise TypeError("Device does not support group 1 data.")
        self._group1_entities += 1
        self._proxy.set_direct("enable_group1_data_requests", True)

    def unregister_group1_entity(self) -> None:
        """Record that a group1 data entity is inactive."""
        if not hasattr(self._proxy, "enable_group1_data_requests"):
            raise TypeError("Device does not support group 1 data.")
        self._group1_entities -= 1
        self._proxy.set_direct(
            "enable_group1_data_requests", self._group1_entities > 0)

    def register_group2_entity(self) -> None:
        """Record that a group2 data entity is active."""
        if not hasattr(self._proxy, "enable_group2_data_requests"):
            raise TypeError("Device does not support group 2 data.")
        self._group2_entities += 1
        self._proxy.set_direct("enable_group2_data_requests", True)

    def unregister_group2_entity(self) -> None:
        """Record that a group2 data entity is inactive."""
        if not hasattr(self._proxy, "enable_group2_data_requests"):
            raise TypeError("Device does not support group 2 data.")
        self._group2_entities -= 1
        self._proxy.set_direct(
            "enable_group2_data_requests", self._group2_entities > 0)

    def register_group5_entity(self) -> None:
        """Record that a group5 data entity is active."""

        if not hasattr(self._proxy, "enable_group5_data_requests"):
            raise TypeError("Device does not support group 5 data.")

        self._group5_entities += 1

        # Enable requests
        self._proxy.set_direct("enable_group5_data_requests", True)

    def unregister_group5_entity(self) -> None:
        """Record that a group5 data entity is inactive."""

        if not hasattr(self._proxy, "enable_group5_data_requests"):
            raise TypeError("Device does not support group 5 data.")

        self._group5_entities -= 1

        # Disable requests if last entity
        self._proxy.set_direct(
            "enable_group5_data_requests", self._group5_entities > 0)

    def register_group7_entity(self) -> None:
        """Record that a group7 data entity is active."""
        if not hasattr(self._proxy, "enable_group7_data_requests"):
            raise TypeError("Device does not support group 7 data.")
        self._group7_entities += 1
        self._proxy.set_direct("enable_group7_data_requests", True)

    def unregister_group7_entity(self) -> None:
        """Record that a group7 data entity is inactive."""
        if not hasattr(self._proxy, "enable_group7_data_requests"):
            raise TypeError("Device does not support group 7 data.")
        self._group7_entities -= 1
        self._proxy.set_direct(
            "enable_group7_data_requests", self._group7_entities > 0)

    def register_group11_entity(self) -> None:
        """Record that a group11 data entity is active."""
        if not hasattr(self._proxy, "enable_group11_data_requests"):
            raise TypeError("Device does not support group 11 data.")
        self._group11_entities += 1
        self._proxy.set_direct("enable_group11_data_requests", True)

    def unregister_group11_entity(self) -> None:
        """Record that a group11 data entity is inactive."""
        if not hasattr(self._proxy, "enable_group11_data_requests"):
            raise TypeError("Device does not support group 11 data.")
        self._group11_entities -= 1
        self._proxy.set_direct(
            "enable_group11_data_requests", self._group11_entities > 0)


class MideaCoordinatorEntity(CoordinatorEntity[MideaDeviceUpdateCoordinator], Generic[MideaDevice]):
    """Coordinator entity for Midea Smart AC."""

    def __init__(self, coordinator: MideaDeviceUpdateCoordinator[MideaDevice]) -> None:
        super().__init__(coordinator)

        # Save reference to device
        self._device: MideaDeviceProxy[MideaDevice] = coordinator.device

    @property
    def available(self) -> bool:
        """Check device availability."""
        return self._device.online


class RoomTestControl(MideaCoordinatorEntity):
    """A local manual-test setting. Never stage a change on the AC proxy."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG

    @property
    def unique_id(self) -> str:
        return f"{self._device.id}-{self._attr_translation_key}"

    @property
    def device_info(self) -> dict:
        return {"identifiers": {(DOMAIN, self._device.id)}}

    @property
    def available(self) -> bool:
        room = self.coordinator.room
        probe = self.coordinator.probe
        return bool(super().available and room and not room.automatic
                    and not (probe and probe.running))


class MideaGroup5Entity(MideaCoordinatorEntity):
    """Entity that relies on Group5 data."""

    async def async_added_to_hass(self) -> None:
        """Run when entity about to be added to hass."""
        # Call super method to ensure lifecycle is properly handled
        await super().async_added_to_hass()

        # Register group 5 sensor with coordinator
        self.coordinator.register_group5_entity()

    async def async_will_remove_from_hass(self) -> None:
        """Run when entity will be removed from hass."""
        # Call super method to ensure lifecycle is properly handled
        await super().async_will_remove_from_hass()

        # Unregister group5 sensor with coordinator
        self.coordinator.unregister_group5_entity()


class MideaGroup1Entity(MideaCoordinatorEntity):
    """Entity that relies on Group 1 data (outdoor unit performance)."""

    async def async_added_to_hass(self) -> None:
        """Run when entity about to be added to hass."""
        await super().async_added_to_hass()
        self.coordinator.register_group1_entity()

    async def async_will_remove_from_hass(self) -> None:
        """Run when entity will be removed from hass."""
        await super().async_will_remove_from_hass()
        self.coordinator.unregister_group1_entity()


class MideaGroup2Entity(MideaCoordinatorEntity):
    """Entity that relies on Group 2 data (indoor fan data)."""

    async def async_added_to_hass(self) -> None:
        """Run when entity about to be added to hass."""
        await super().async_added_to_hass()
        self.coordinator.register_group2_entity()

    async def async_will_remove_from_hass(self) -> None:
        """Run when entity will be removed from hass."""
        await super().async_will_remove_from_hass()
        self.coordinator.unregister_group2_entity()


class MideaGroup7Entity(MideaCoordinatorEntity):
    """Entity that relies on Group 7 data (outdoor unit power)."""

    async def async_added_to_hass(self) -> None:
        """Run when entity about to be added to hass."""
        await super().async_added_to_hass()
        self.coordinator.register_group7_entity()

    async def async_will_remove_from_hass(self) -> None:
        """Run when entity will be removed from hass."""
        await super().async_will_remove_from_hass()
        self.coordinator.unregister_group7_entity()


class MideaGroup11Entity(MideaCoordinatorEntity):
    """Entity that relies on Group 11 data (louver angles)."""

    async def async_added_to_hass(self) -> None:
        """Run when entity about to be added to hass."""
        await super().async_added_to_hass()
        self.coordinator.register_group11_entity()

    async def async_will_remove_from_hass(self) -> None:
        """Run when entity will be removed from hass."""
        await super().async_will_remove_from_hass()
        self.coordinator.unregister_group11_entity()
