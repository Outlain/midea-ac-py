"""Home Assistant controls for manual Follow Me diagnostics."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from homeassistant.core import HomeAssistant
from msmart.device import AirConditioner as AC
from pytest_homeassistant.common import MockConfigEntry

from custom_components.midea_ac import button, number, select, sensor, switch
from custom_components.midea_ac.const import DOMAIN
from custom_components.midea_ac.coordinator import MideaDeviceUpdateCoordinator
from custom_components.midea_ac.probe import SCENARIOS
from custom_components.midea_ac.room_sensor import CONF_ROOM


async def test_device_actions_use_coordinator(hass: HomeAssistant) -> None:
    """Display and self clean must share the coordinator with timed reports."""
    device = AC("0.0.0.0", 1234, 6444)
    coordinator = MideaDeviceUpdateCoordinator(hass, device)
    coordinator.run_device_action = AsyncMock()
    coordinator.async_request_refresh = AsyncMock()
    await button.MideaButton(coordinator, "start_self_clean").async_press()
    coordinator.run_device_action.assert_awaited_once_with(
        device.start_self_clean)
    coordinator.run_device_action.reset_mock()
    await switch.MideaDisplaySwitch(coordinator).async_turn_on()
    coordinator.run_device_action.assert_awaited_once_with(
        device.toggle_display)
    coordinator.async_request_refresh.assert_awaited_once_with()
    await coordinator.async_shutdown()


async def test_probe_controls(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Expose controls only for room setups and keep diagnostic settings local."""
    mock_config_entry.add_to_hass(hass)
    device = AC("0.0.0.0", 1234, 6444)
    device._online = True
    coordinator = MideaDeviceUpdateCoordinator(hass, device)
    hass.data.setdefault(DOMAIN, {})[mock_config_entry.entry_id] = coordinator

    async def controls():
        entities = []
        for platform in (button, number, select, sensor, switch):
            await platform.async_setup_entry(hass, mock_config_entry, entities.extend)
        return {entity.unique_id.removeprefix("1234-"): entity for entity in entities}

    assert not any(key.startswith("follow_me_") for key in await controls())
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_ROOM: "sensor.room_temperature"}
    )
    coordinator.configure_room_sensor(device, mock_config_entry.options)
    assert coordinator.probe is not None
    probe = coordinator.probe = SimpleNamespace(
        selection=SCENARIOS[0], enable_delay=0.7, pair_delay=1.16,
        running=False, start=Mock(return_value=True), stop=AsyncMock(),
        status="Ready", attributes={"completed": 0},
    )
    entities = await controls()
    selection = entities["follow_me_test_combination"]
    pair = entities["follow_me_pair_delay"]
    enable = entities["follow_me_enable_delay"]
    temperature = entities["follow_me_test_temperature"]
    armed = entities["use_test_temperature_once"]
    run_all = entities["follow_me_test_all"]
    run_selected = entities["follow_me_test_selected"]
    stop = entities["follow_me_test_stop"]
    progress = entities["follow_me_test_progress"]
    legacy = entities["room_temperature_test_81"]
    assert not stop.available
    assert selection.current_option == SCENARIOS[0]
    assert (pair.native_value, enable.native_value) == (1.16, 0.7)
    await selection.async_select_option(SCENARIOS[-1])
    await pair.async_set_native_value(1.22)
    await enable.async_set_native_value(0.46)
    await pair.async_set_native_value(0.1)
    await enable.async_set_native_value(3.01)
    await selection.async_select_option("invalid")
    assert probe.selection == SCENARIOS[-1]
    assert (probe.pair_delay, probe.enable_delay) == (1.22, 0.46)
    assert not coordinator.device.has_pending_changes
    probe.start.assert_not_called()
    await run_selected.async_press()
    probe.start.assert_called_once_with(all_tests=False)
    await run_all.async_press()
    probe.start.assert_called_with(all_tests=True)
    assert not armed.is_on

    probe.running = True
    locked = (selection, pair, enable, temperature,
              armed, run_all, run_selected, legacy)
    assert not any(entity.available for entity in locked)
    await temperature.async_set_native_value(86)
    await armed.async_turn_on()
    await selection.async_select_option(SCENARIOS[0])
    await pair.async_set_native_value(2)
    assert not armed.is_on and temperature.native_value == 80
    assert probe.selection == SCENARIOS[-1] and probe.pair_delay == 1.22
    device._online = False
    probe.status = "Running"
    probe.attributes = {"completed": 2}
    assert progress.available and stop.available
    assert progress.native_value == "Running"
    assert progress.extra_state_attributes == {"completed": 2}
    await stop.async_press()
    probe.stop.assert_awaited_once_with()
    device._online = True
    probe.running = False
    coordinator.room.automatic = True
    assert not any(entity.available for entity in locked)
    assert progress.available
    await coordinator.async_shutdown()
