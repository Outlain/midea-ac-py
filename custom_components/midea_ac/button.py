"""Button platform for Midea Smart AC."""
from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import MideaCoordinatorEntity, MideaDeviceUpdateCoordinator
from .room_sensor import CONF_ROOM

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    add_entities: AddEntitiesCallback,
) -> None:
    """Setup the button platform for Midea Smart AC."""

    _LOGGER.info("Setting up button platform.")

    # Fetch coordinator from global data
    coordinator = hass.data[DOMAIN][config_entry.entry_id]
    device = coordinator.device

    # Create entities for supported features
    entities = []
    if hasattr(device, "start_self_clean") and getattr(device, "supports_self_clean", False):
        entities.append(MideaButton(coordinator,
                                    "start_self_clean",
                                    "self_clean",
                                    entity_category=EntityCategory.DIAGNOSTIC,
                                    ))
    if config_entry.options.get(CONF_ROOM) and coordinator.room:
        entities.append(RoomTestButton(coordinator, "room_temperature_test",
                                       "room_temperature_test",
                                       entity_category=EntityCategory.CONFIG))
    add_entities(entities)


class MideaButton(MideaCoordinatorEntity, ButtonEntity):
    """Button for Midea AC."""

    def __init__(self,
                 coordinator: MideaDeviceUpdateCoordinator,
                 method: str,
                 translation_key:  str | None = None,
                 *,
                 entity_category: EntityCategory = None) -> None:
        MideaCoordinatorEntity.__init__(self, coordinator)

        self._method = method
        self._entity_category = entity_category
        self._attr_translation_key = translation_key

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
        return f"{self._device.id}-{self._method}"

    @property
    def entity_category(self) -> str:
        """Return the entity category of this entity."""
        return self._entity_category

    async def async_press(self) -> None:
        """Handle the button press."""
        # Call the buttons method
        if method := getattr(self._device, self._method, None):
            await method()


class RoomTestButton(MideaButton):
    """Test the selected sensor before opting in to recurring updates."""

    @property
    def available(self) -> bool:
        room = self.coordinator.room
        return bool(super().available and room and not room.automatic)

    async def async_press(self) -> None:
        if not await self.coordinator.test_room_sensor():
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="room_test_failed"
            )
