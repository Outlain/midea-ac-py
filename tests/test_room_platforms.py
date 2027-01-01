"""Exercise the room controls with Home Assistant and a simulated AC."""

from types import SimpleNamespace
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from msmart.device import AirConditioner as AC
from pytest_homeassistant.common import MockConfigEntry

from custom_components.midea_ac import (async_unload_entry, button, number,
                                        sensor, switch)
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
    by_id = {b.unique_id: b for b in buttons if isinstance(
        b, button.RoomTestButton)}
    test_button = by_id["1234-room_temperature_test"]
    alternate = by_id["1234-room_temperature_test_81"]
    status, = [s for s in sensors if isinstance(s, sensor.RoomStatusSensor)]
    assert test_button.available and alternate.available

    async def report(temperature):
        device.follow_me = True

    with (
        patch.object(device, "refresh"),
        patch("custom_components.midea_ac.room_sensor.send_standard_follow_me",
              return_value=SimpleNamespace(follow_me=False, indoor_temperature=18)) as standard,
        patch.object(device, "send_follow_me_temperature", side_effect=report) as send,
        patch.object(device, "apply") as apply,
        patch("homeassistant.config_entries.ConfigEntries.async_unload_platforms",
              return_value=True),
    ):
        await coordinator.async_refresh()
        assert status.native_value == "Ready for test"
        await alternate.async_press()
        await coordinator.async_refresh()
        standard.assert_awaited_once_with(device, 24.5)
        assert status.extra_state_attributes["last_command"] == "Standard (0x81)"
        assert status.extra_state_attributes["indoor_reply_f"] == 64.4
        assert status.extra_state_attributes["next_poll_utc"]
        apply.assert_not_awaited()
        send.assert_not_awaited()
        await test_button.async_press()
        await coordinator.async_refresh()
        standard.assert_awaited_once()
        assert status.extra_state_attributes["last_command"] == "Default"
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


async def test_local_temperature_controls(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """The local number and switch cannot write the AC or enable a timer."""
    entity_id = "sensor.bedroom_temperature"
    hass.states.async_set(entity_id, "68", {"unit_of_measurement": "°F"})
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
    controls = []
    for platform in (number, switch, button):
        await platform.async_setup_entry(hass, mock_config_entry, controls.extend)
    entities = {entity.unique_id: entity for entity in controls}
    temperature = entities["1234-follow_me_test_temperature"]
    armed = entities["1234-use_test_temperature_once"]
    alternate = entities["1234-room_temperature_test_81"]
    assert temperature.native_value == 80
    assert not armed.is_on
    with (
        patch.object(device, "refresh") as refresh,
        patch.object(device, "apply") as apply,
        patch("custom_components.midea_ac.room_sensor.send_standard_follow_me",
              return_value=SimpleNamespace(follow_me=False, indoor_temperature=17)) as send,
    ):
        await temperature.async_set_native_value(86)
        await armed.async_turn_on()
        await armed.async_turn_off()
        assert not armed.is_on
        await armed.async_turn_on()
        assert armed.is_on
        send.assert_not_awaited()
        refresh.assert_not_awaited()
        await alternate.async_press()
        assert not armed.is_on
        send.assert_awaited_once_with(device, 30)
        assert coordinator.room.attributes["last_attempt_source"] == "Test temperature"
        assert coordinator.room.attributes["requested_test_f"] == 86
        await alternate.async_press()
        send.assert_awaited_with(device, 20)
        assert coordinator.room.attributes["last_attempt_source"] == entity_id
        assert device.target_temperature == 21
        apply.assert_not_awaited()
    await coordinator.async_shutdown()
