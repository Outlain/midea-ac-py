"""Exercise the room controls with Home Assistant and a simulated AC."""

from unittest.mock import patch

from homeassistant.core import HomeAssistant
from msmart.device import AirConditioner as AC
from pytest_homeassistant.common import MockConfigEntry

from custom_components.midea_ac import async_unload_entry, button, sensor
from custom_components.midea_ac.const import DOMAIN
from custom_components.midea_ac.coordinator import MideaDeviceUpdateCoordinator
from custom_components.midea_ac.room_sensor import CONF_ROOM


async def test_room_platforms_and_clear(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the device button, diagnostic and removal of the room selection."""
    entity_id = "sensor.bedroom_temperature"
    hass.states.async_set(entity_id, "75.9", {"unit_of_measurement": "°F"})
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_ROOM: entity_id}
    )
    device = AC("0.0.0.0", 1234, 6444)
    device._online = True
    device.power_state = True
    device.operational_mode = AC.OperationalMode.COOL
    device.target_temperature = 21
    coordinator = MideaDeviceUpdateCoordinator(hass, device)
    hass.data.setdefault(DOMAIN, {})[mock_config_entry.entry_id] = coordinator
    coordinator.configure_room_sensor(device, mock_config_entry.options)

    buttons, sensors = [], []
    await button.async_setup_entry(hass, mock_config_entry, buttons.extend)
    await sensor.async_setup_entry(hass, mock_config_entry, sensors.extend)
    test_button, = [b for b in buttons if isinstance(b, button.RoomTestButton)]
    status, = [s for s in sensors if isinstance(s, sensor.RoomStatusSensor)]
    assert test_button.available

    async def report(temperature):
        device.follow_me = True

    with (
        patch.object(device, "refresh"),
        patch.object(device, "send_follow_me_temperature", side_effect=report) as send,
        patch.object(device, "apply") as apply,
        patch("homeassistant.config_entries.ConfigEntries.async_unload_platforms",
              return_value=True),
    ):
        await coordinator.async_refresh()
        assert status.native_value == "Ready for test"
        send.assert_not_awaited()
        await test_button.async_press()
        await coordinator.async_refresh()
        send.assert_awaited_once_with(24.5)
        assert status.extra_state_attributes["follow_me_reported"] is True
        assert status.extra_state_attributes["last_attempt_celsius"] == 24.5
        # OptionsFlowWithReload changes entry.options before unloading the old device.
        hass.config_entries.async_update_entry(mock_config_entry, options={})
        assert await async_unload_entry(hass, mock_config_entry)
        apply.assert_awaited_once()
        assert device.follow_me is False
        assert device.power_state is True
        assert device.target_temperature == 21
    await coordinator.async_shutdown()
