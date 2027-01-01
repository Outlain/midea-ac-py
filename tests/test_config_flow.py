"""Tests for the config flow."""

import logging
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (CONF_COUNTRY_CODE, CONF_HOST, CONF_ID,
                                 CONF_PORT, CONF_TOKEN)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from msmart.cloud import CloudError, NetHomePlusCloud
from msmart.const import DeviceType
from msmart.device import AirConditioner as AC
from msmart.lan import AuthenticationError, ProtocolError
from pytest_homeassistant.common import MockConfigEntry

from custom_components.midea_ac.const import *
from custom_components.midea_ac.probe_notify import CONF_SUCCESS_NOTIFY

logging.basicConfig(level=logging.DEBUG)
_LOGGER = logging.getLogger(__name__)


async def test_config_flow_options(hass: HomeAssistant) -> None:
    """Test the config flow starts with a menu with import, manual and discovery options."""
    # Check initial flow is a menu with three options
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["step_id"] == "user"
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["lan_backup", "manual", "discover"]

    # Check discover flow can be started
    discover_form_result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "discover"}
    )
    assert discover_form_result["type"] is FlowResultType.FORM
    assert discover_form_result["step_id"] == "discover"
    assert not discover_form_result["errors"]

    # Check manual flow can be started
    manual_form_result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "manual"}
    )
    assert manual_form_result["type"] is FlowResultType.FORM
    assert manual_form_result["step_id"] == "manual"
    assert not manual_form_result["errors"]


async def test_discover_flow_no_devices_found(hass: HomeAssistant) -> None:
    """Test the discover flow aborts with no_devices_found when nothing is discovered."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "discover"}
    )
    assert result

    with patch(
        "custom_components.midea_ac.config_flow.Discover.discover",
        new_callable=AsyncMock,
        return_value=[]
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: ""}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_discover_flow_already_configured_devices_found(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    create_mock_device
) -> None:
    """Test the discover flow surfaces already-configured devices when no new device is found."""
    # Add config entry for existing device
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "discover"}
    )
    assert result

    # Create mock device for discovery
    mock_device = create_mock_device(
        int(mock_config_entry.unique_id),
        "10.0.0.40",
        "net_ac_6888",
    )

    with patch(
        "custom_components.midea_ac.config_flow.Discover.discover",
        new_callable=AsyncMock,
        return_value=[mock_device]
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: ""}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured_devices_found"
    assert result["description_placeholders"] == {
        "devices": "- net_ac_6888 - 1234 (10.0.0.40)"
    }


async def test_discover_flow_new_and_already_configured_devices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    create_mock_device
) -> None:
    """Test the discover flow only lists new devices when both new and already-configured devices are found."""
    # Add config entry for existing device
    mock_config_entry.add_to_hass(hass)

    # Create mock devices for discovery
    mock_existing_device = create_mock_device(
        int(mock_config_entry.unique_id),
        "10.0.0.40",
        "net_ac_6888"
    )

    mock_new_device = create_mock_device(
        5678,
        "10.0.0.41",
        "net_ac_1234"
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "discover"}
    )
    assert result

    with patch(
        "custom_components.midea_ac.config_flow.Discover.discover",
        new_callable=AsyncMock,
        return_value=[mock_existing_device, mock_new_device]
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: ""}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pick_device"

    # Get the device ID passed to the form
    device_ids = result["data_schema"].schema[CONF_ID].container.keys()

    # Assert only the new device is present
    assert mock_new_device.id in device_ids
    assert mock_existing_device.id not in device_ids


def test_cloud_country_codes_are_known_to_msmart() -> None:
    """Test every selectable cloud region has credentials in msmart-ng."""
    assert set(CONF_CLOUD_COUNTRY_CODES) <= set(
        NetHomePlusCloud.CLOUD_CREDENTIALS)
    assert CONF_DEFAULT_CLOUD_COUNTRY in NetHomePlusCloud.CLOUD_CREDENTIALS


@pytest.mark.parametrize(
    "country_code",
    CONF_CLOUD_COUNTRY_CODES
)
async def test_discover_flow_uses_selected_region(
    hass: HomeAssistant,
    country_code: str,
) -> None:
    """Test the selected country is passed to discovery as the cloud region."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "discover"}
    )
    assert result

    # Check cloud region is passed to discover method
    with patch(
        "custom_components.midea_ac.config_flow.Discover.discover",
        new_callable=AsyncMock,
        return_value=[]
    ) as mock_discover:
        await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: "", CONF_COUNTRY_CODE: country_code}
        )

    mock_discover.assert_awaited_once()
    kwargs = mock_discover.await_args.kwargs

    # Region must be forwarded so msmart-ng selects the right credentials
    assert kwargs["region"] == country_code

    # The integration must not supply its own credentials
    assert "account" not in kwargs
    assert "password" not in kwargs

    # Restart flow
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "discover"}
    )
    assert result

    # Check cloud region is passed to discover_single method
    with patch(
        "custom_components.midea_ac.config_flow.Discover.discover_single",
        new_callable=AsyncMock,
        return_value=None
    ) as mock_discover_single:
        await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: "10.0.0.41",
                        CONF_COUNTRY_CODE: country_code}
        )

    mock_discover_single.assert_awaited_once()
    kwargs = mock_discover_single.await_args.kwargs

    # Region must be forwarded so msmart-ng selects the right credentials
    assert kwargs["region"] == country_code

    # The integration must not supply its own credentials
    assert "account" not in kwargs
    assert "password" not in kwargs


async def test_discover_flow_cloud_error(
        hass: HomeAssistant,
        create_mock_device
) -> None:
    """Test the discover flow aborts with cloud_connection_failed if a cloud exception is thrown."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "discover"}
    )
    assert result

    mock_device = create_mock_device()

    with patch(
        "custom_components.midea_ac.config_flow.Discover.discover",
        new_callable=AsyncMock,
        return_value=[mock_device]
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: ""}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pick_device"

    with patch(
        "custom_components.midea_ac.config_flow.Discover.connect",
        side_effect=CloudError(
            "Failed to login to cloud. Code: 3102, Message: this account does not exist")
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_ID: mock_device.id}
        )

    # Flow should abort with a reason
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cloud_connection_failed"


async def test_discover_flow_cant_connect(
        hass: HomeAssistant,
        create_mock_device
) -> None:
    """Test the discover flow aborts with cannot_connect a device can't connect."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "discover"}
    )
    assert result

    mock_device = create_mock_device()

    with patch(
        "custom_components.midea_ac.config_flow.Discover.discover",
        new_callable=AsyncMock,
        return_value=[mock_device]
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: ""}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pick_device"

    with patch(
        "custom_components.midea_ac.config_flow.Discover.connect",
        return_value=False
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_ID: mock_device.id}
        )

    # Connection should fail
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


async def test_manual_flow_invalid_input(hass: HomeAssistant) -> None:
    """Test the manual flow validates input."""
    # Start the flow
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "manual"}
    )
    assert result

    # Test various invalid input combinations
    invalid_input = [
        {
            CONF_HOST: None
        },
        {
            CONF_HOST: "localhost",
            CONF_PORT: None
        },
        {
            CONF_HOST: "localhost",
            CONF_PORT: 6444,
            CONF_ID: None
        },
        {
            CONF_HOST: "localhost",
            CONF_PORT: 6444,
            CONF_ID: "1234",
            CONF_DEVICE_TYPE: None
        }
    ]
    for input in invalid_input:
        with pytest.raises(InvalidData):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                user_input=input
            )

    # Check that invalid token/keys formats throw an error
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: "localhost",
            CONF_PORT: 6444,
            CONF_ID: "1234",
            CONF_DEVICE_TYPE: "AC",
            CONF_TOKEN: "not_hex_string",
            CONF_KEY: "also_not_hex"

        }
    )
    assert result

    # Inputs should be marked as invalid
    assert result["errors"] == {
        CONF_TOKEN: "invalid_hex_format",
        CONF_KEY: "invalid_hex_format"
    }


async def test_manual_flow_cant_connect_v2(hass: HomeAssistant) -> None:
    """Test the manual flow returns error when connection fails on V2 devices."""
    # Start the flow
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "manual"}
    )
    assert result

    # Patch construct to build a mock device that isn't online
    with patch("custom_components.midea_ac.config_flow.Device.construct", autospec=True) as mock_construct:
        device = MagicMock(spec=AC)
        device.refresh = AsyncMock()
        type(device).online = PropertyMock(return_value=False)
        mock_construct.return_value = device

        # Configure V2 device
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: "localhost",
                CONF_PORT: 6444,
                CONF_ID: "1234",
                CONF_DEVICE_TYPE: "AC"
            }
        )
        assert result

        # Refresh should be called
        device.refresh.assert_awaited_once()

        # Authenticate should be called
        device.authenticate.assert_not_awaited()

        # Connection should fail
        assert result["errors"] == {"base": "cannot_connect"}


async def test_manual_flow_cant_connect_v3(hass: HomeAssistant) -> None:
    """Test the manual flow returns error when authenticate succeeds but refresh fails."""
    # Start the flow
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "manual"}
    )
    assert result

    # Patch construct to build a mock device that isn't online
    with patch("custom_components.midea_ac.config_flow.Device.construct", autospec=True) as mock_construct:
        device = MagicMock(spec=AC)
        device.refresh = AsyncMock()
        type(device).online = PropertyMock(return_value=False)
        mock_construct.return_value = device

        # Configure V3 device
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: "localhost",
                CONF_PORT: 6444,
                CONF_ID: "1234",
                CONF_DEVICE_TYPE: "AC",
                CONF_TOKEN: "1234",
                CONF_KEY: "1234",

            }
        )
        assert result

        # Authenticate should be called
        device.authenticate.assert_awaited_once()

        # Refresh should be not called
        device.refresh.assert_awaited_once()

        # Connection should fail
        assert result["errors"] == {"base": "cannot_connect"}


async def test_manual_flow_cant_authenticate(hass: HomeAssistant) -> None:
    """Test the manual flow returns error when authentication fails."""
    # Start the flow
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "manual"}
    )
    assert result

    # Patch construct to build a mock device that fails to authenticate
    with patch("custom_components.midea_ac.config_flow.Device.construct", autospec=True) as mock_construct:
        device = MagicMock(spec=AC)
        device.authenticate = AsyncMock(side_effect=AuthenticationError)
        device.refresh = AsyncMock()
        type(device).online = PropertyMock(return_value=False)
        mock_construct.return_value = device

        # Configure V3 device
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: "localhost",
                CONF_PORT: 6444,
                CONF_ID: "1234",
                CONF_DEVICE_TYPE: "AC",
                CONF_TOKEN: "1234",
                CONF_KEY: "1234",
            }
        )
        assert result

        # Authenticate should be called
        device.authenticate.assert_awaited_once()

        # Refresh should be not called
        device.refresh.assert_not_awaited()

        # Connection should fail
        assert result["errors"] == {"base": "cannot_connect"}


async def test_manual_flow_unsupported_device(hass: HomeAssistant) -> None:
    """Test the manual flow when an unsupported device is configured."""
    # Start the flow
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "manual"}
    )
    assert result

    # Patch construct to build a mock device that is online but unsupported
    with patch("custom_components.midea_ac.config_flow.Device.construct", autospec=True) as mock_construct:
        device = MagicMock(spec=AC)
        device.refresh = AsyncMock()
        type(device).online = PropertyMock(return_value=True)
        type(device).supported = PropertyMock(return_value=False)
        mock_construct.return_value = device

        # Configure the device
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: "localhost",
                CONF_PORT: 6444,
                CONF_ID: "1234",
                CONF_DEVICE_TYPE: "AC"
            }
        )
        assert result

        # Refresh should be called
        device.refresh.assert_awaited_once()

        # Connection should fail
        assert result["errors"] == {"base": "unsupported_device"}


async def test_manual_flow_ac_device(hass: HomeAssistant) -> None:
    """Test the manual flow when creating an AC device."""
    # Start the flow
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "manual"}
    )
    assert result

    # Patch AC device refresh method
    with (
        patch("custom_components.midea_ac.async_setup_entry", return_value=True),
        patch("custom_components.midea_ac.config_flow.AC.refresh") as refresh_mock,
        patch("custom_components.midea_ac.config_flow.AC.online", new_callable=PropertyMock) as online_mock,
        patch("custom_components.midea_ac.config_flow.AC.supported", new_callable=PropertyMock) as supported_mock
    ):

        # Mock device online and supported
        online_mock.return_value = True
        supported_mock.return_value = True

        # Configure AC device
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: "localhost",
                CONF_PORT: 6444,
                CONF_ID: "1234",
                CONF_DEVICE_TYPE: "AC",
            }
        )
        assert result

        # Refresh should be called
        refresh_mock.assert_awaited_once()

        # No errors
        assert "errors" not in result


async def test_manual_flow_cc_device(hass: HomeAssistant) -> None:
    """Test the manual flow when creating a CC device."""
    # Start the flow
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "manual"}
    )
    assert result

    # Patch CC device refresh method
    with (
        patch("custom_components.midea_ac.async_setup_entry", return_value=True),
        patch("custom_components.midea_ac.config_flow.CC.refresh") as refresh_mock,
        patch("custom_components.midea_ac.config_flow.CC.online", new_callable=PropertyMock) as online_mock,
        patch("custom_components.midea_ac.config_flow.CC.supported", new_callable=PropertyMock) as supported_mock
    ):

        # Mock device online and supported
        online_mock.return_value = True
        supported_mock.return_value = True

        # Configure CC device
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: "localhost",
                CONF_PORT: 6444,
                CONF_ID: "1234",
                CONF_DEVICE_TYPE: "CC",
            }
        )
        assert result

        # Refresh should be called
        refresh_mock.assert_awaited_once()

        # No errors
        assert "errors" not in result


async def test_default_options_isolation(
    hass: HomeAssistant,
) -> None:
    """Test that configuring an AC device doesn't affect the default options given to a CC device configured afterward."""

    # Configure an AC device first
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "manual"}
    )
    assert result

    with (
        patch("custom_components.midea_ac.async_setup_entry", return_value=True),
        patch("custom_components.midea_ac.config_flow.AC.refresh"),
        patch("custom_components.midea_ac.config_flow.AC.online",
              new_callable=PropertyMock(return_value=True)),
        patch("custom_components.midea_ac.config_flow.AC.supported",
              new_callable=PropertyMock(return_value=True)),
    ):
        # Configure device
        ac_result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: "localhost",
                CONF_PORT: 6444,
                CONF_ID: "1234",
                CONF_DEVICE_TYPE: "AC",
            },
        )

    assert ac_result["type"] is FlowResultType.CREATE_ENTRY

    # Assert AC specific options are present
    options = ac_result["result"].options
    assert CONF_BEEP in options
    assert CONF_FAN_SPEED_STEP in options
    assert CONF_ENERGY_SENSOR in options
    assert CONF_POWER_SENSOR in options
    assert CONF_WORKAROUNDS in options

    # Now configure an unrelated CC device
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "manual"}
    )
    assert result

    with (
        patch("custom_components.midea_ac.async_setup_entry", return_value=True),
        patch("custom_components.midea_ac.config_flow.CC.refresh"),
        patch("custom_components.midea_ac.config_flow.CC.online",
              new_callable=PropertyMock(return_value=True)),
        patch("custom_components.midea_ac.config_flow.CC.supported",
              new_callable=PropertyMock(return_value=True)),
    ):
        # Configure device
        cc_result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: "localhost",
                CONF_PORT: 6444,
                CONF_ID: "5678",
                CONF_DEVICE_TYPE: "CC",
            },
        )

    assert cc_result["type"] is FlowResultType.CREATE_ENTRY

    # Assert no AC options are present in CC device
    options = cc_result["result"].options
    assert CONF_BEEP not in options
    assert CONF_FAN_SPEED_STEP not in options
    assert CONF_ENERGY_SENSOR not in options
    assert CONF_POWER_SENSOR not in options
    assert CONF_WORKAROUNDS not in options


async def test_options_flow_init(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the integration options flow works and default options are set."""

    # Patch refresh and get_capabilities calls to allow integration to setup
    with (patch("custom_components.midea_ac.config_flow.AC.get_capabilities"),
          patch("custom_components.midea_ac.config_flow.AC.refresh")):
        # Add mock config entry to HASS and setup integration
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.entry_id in hass.data[DOMAIN]
    assert mock_config_entry.state is ConfigEntryState.LOADED

    # Show options form
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["step_id"] == "init"
    assert result["type"] is FlowResultType.FORM
    assert not result["errors"]

    with patch("custom_components.midea_ac.async_setup_entry",
               return_value=True) as mock_setup_entry:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={
                CONF_BEEP: False,
                CONF_UPDATE_INTERVAL: 20,
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {
        CONF_BEEP: False,
        CONF_UPDATE_INTERVAL: 20,
    }
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize("phones", [[], ["notify.mobile_app_iphone"],
                                    ["notify.mobile_app_iphone", "notify.mobile_app_tablet"]])
async def test_phone_choices_inline(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, phones: list[str]
) -> None:
    """Keep an explicit local choice even on servers without phone actions."""
    mock_config_entry.add_to_hass(hass)
    with patch("custom_components.midea_ac.config_flow.mobile_services", return_value=phones):
        result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
        fields = result["data_schema"].schema
        marker = next(iter(fields))
        assert marker == CONF_SUCCESS_NOTIFY
        selector = fields[marker].config
        assert selector["mode"] == "list"
        local, *targets = selector["options"]
        assert local["label"].startswith("Home Assistant only")
        assert marker.description["suggested_value"] == local["value"]
        assert [target["value"] for target in targets] == phones
        selected = phones[0] if phones else local["value"]
        with patch("custom_components.midea_ac.async_setup_entry", return_value=True):
            saved = await hass.config_entries.options.async_configure(
                result["flow_id"], user_input={CONF_SUCCESS_NOTIFY: selected})
            await hass.async_block_till_done()
        assert saved["type"] is FlowResultType.CREATE_ENTRY
        assert mock_config_entry.options.get(
            CONF_SUCCESS_NOTIFY) == (phones[0] if phones else None)


async def test_reconfigure_flow_invalid_input(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the reconfigure flow validates input."""

    # Patch refresh and get_capabilities calls to allow integration to setup
    with (patch("custom_components.midea_ac.config_flow.AC.get_capabilities"),
          patch("custom_components.midea_ac.config_flow.AC.refresh")):
        # Add mock config entry to HASS and setup integration
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.entry_id in hass.data[DOMAIN]
    assert mock_config_entry.state is ConfigEntryState.LOADED

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": mock_config_entry.entry_id,
        }
    )
    assert result

    invalid_input = [
        {
            CONF_HOST: None
        },
        {
            CONF_HOST: "localhost",
            CONF_PORT: None
        }
    ]
    for input in invalid_input:
        with pytest.raises(InvalidData):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                user_input=input
            )

    # Check that invalid token/keys formats throw an error
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: "localhost",
            CONF_PORT: 6444,
            CONF_TOKEN: "not_hex_string",
            CONF_KEY: "also_not_hex"

        }
    )
    assert result

    # Inputs should be marked as invalid
    assert result["errors"] == {
        CONF_TOKEN: "invalid_hex_format",
        CONF_KEY: "invalid_hex_format"
    }


async def test_reconfigure_flow_cant_connect_v2(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the reconfigure flow returns error when connection fails."""

    # Patch refresh and get_capabilities calls to allow integration to setup
    with (patch("custom_components.midea_ac.config_flow.AC.get_capabilities"),
          patch("custom_components.midea_ac.config_flow.AC.refresh")):
        # Add mock config entry to HASS and setup integration
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.entry_id in hass.data[DOMAIN]
    assert mock_config_entry.state is ConfigEntryState.LOADED

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": mock_config_entry.entry_id,
        }
    )
    assert result

    # Patch construct to build a mock device that isn't online
    with patch("custom_components.midea_ac.config_flow.Device.construct", autospec=True) as mock_construct:
        device = MagicMock(spec=AC)
        device.authenticate = AsyncMock()
        device.refresh = AsyncMock()
        type(device).online = PropertyMock(return_value=False)
        mock_construct.return_value = device

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: "localhost",
                CONF_PORT: 6444,
            }
        )
        assert result

        # Refresh should be called
        device.refresh.assert_awaited_once()

        # Authenticate shouldn't be called
        device.authenticate.assert_not_awaited()

        # Connection should fail
        assert result["errors"] == {"base": "cannot_connect"}


async def test_reconfigure_flow_cant_connect_v3(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the reconfigure flow returns error when authenticate succeeds but refresh fails."""

    # Patch refresh and get_capabilities calls to allow integration to setup
    with (patch("custom_components.midea_ac.config_flow.AC.get_capabilities"),
          patch("custom_components.midea_ac.config_flow.AC.refresh")):
        # Add mock config entry to HASS and setup integration
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.entry_id in hass.data[DOMAIN]
    assert mock_config_entry.state is ConfigEntryState.LOADED

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": mock_config_entry.entry_id,
        }
    )
    assert result

    # Patch construct to build a mock device that isn't online
    with patch("custom_components.midea_ac.config_flow.Device.construct", autospec=True) as mock_construct:
        device = MagicMock(spec=AC)
        device.authenticate = AsyncMock()
        device.refresh = AsyncMock()
        type(device).online = PropertyMock(return_value=False)
        mock_construct.return_value = device

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: "localhost",
                CONF_PORT: 6444,
                CONF_TOKEN: "1234",
                CONF_KEY: "1234",
            }
        )
        assert result

        # Authenticate should be called
        device.authenticate.assert_awaited_once()

        # Refresh should be called
        device.refresh.assert_awaited_once()

        # Connection should fail
        assert result["errors"] == {"base": "cannot_connect"}


async def test_reconfigure_flow_cant_authenticate(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the reconfigure flow returns error when authentication fails."""

    # Patch refresh and get_capabilities calls to allow integration to setup
    with (patch("custom_components.midea_ac.config_flow.AC.get_capabilities"),
          patch("custom_components.midea_ac.config_flow.AC.refresh")):
        # Add mock config entry to HASS and setup integration
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.entry_id in hass.data[DOMAIN]
    assert mock_config_entry.state is ConfigEntryState.LOADED

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": mock_config_entry.entry_id,
        }
    )
    assert result

    # Patch construct to build a mock device that can't authenticate
    with patch("custom_components.midea_ac.config_flow.Device.construct", autospec=True) as mock_construct:
        device = MagicMock(spec=AC)
        device.authenticate = AsyncMock(side_effect=AuthenticationError)
        device.refresh = AsyncMock()
        type(device).online = PropertyMock(return_value=False)
        mock_construct.return_value = device

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: "localhost",
                CONF_PORT: 6444,
                CONF_TOKEN: "1234",
                CONF_KEY: "1234"

            }
        )
        assert result

        # Authenticate should be called
        device.authenticate.assert_awaited_once()

        # Refresh should be not called
        device.refresh.assert_not_awaited()

        # Connection should fail
        assert result["errors"] == {"base": "cannot_connect"}


async def test_reconfigure_flow_unsupported_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the reconfigure flow when an unsupported device is configured."""

    # Patch refresh and get_capabilities calls to allow integration to setup
    with (patch("custom_components.midea_ac.config_flow.AC.get_capabilities"),
          patch("custom_components.midea_ac.config_flow.AC.refresh")):
        # Add mock config entry to HASS and setup integration
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.entry_id in hass.data[DOMAIN]
    assert mock_config_entry.state is ConfigEntryState.LOADED

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": mock_config_entry.entry_id,
        }
    )
    assert result

    # Patch construct to build a mock device that is online but unsupported
    with patch("custom_components.midea_ac.config_flow.Device.construct", autospec=True) as mock_construct:
        device = MagicMock(spec=AC)
        device.refresh = AsyncMock()
        type(device).online = PropertyMock(return_value=True)
        type(device).supported = PropertyMock(return_value=False)
        mock_construct.return_value = device

        # Manually configure a device
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: "localhost",
                CONF_PORT: 6444,
            }
        )
        assert result

        # Refresh should be called
        device.refresh.assert_awaited_once()

        # Connection should fail
        assert result["errors"] == {"base": "unsupported_device"}


async def test_backup_flow(hass: HomeAssistant) -> None:
    """A mismatch blocks authentication. A verified AC uses only local credentials."""
    import json

    mock_record = {
        "device_id": 123, "type": 172, "protocol": 3, "ip_address": "192.168.0.50",
        "port": 6444, "token": "ab" * 64, "key": "de" * 32,
    }
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    flow_id = result["flow_id"]
    result = await flow.async_configure(flow_id, {"next_step_id": "lan_backup"})
    assert result["step_id"] == "lan_backup"
    result = await flow.async_configure(flow_id, {"backup_text": "{}"})
    assert result["errors"]["base"] == "invalid_backup"
    with (
        patch("custom_components.midea_ac.async_setup_entry", return_value=True),
        patch("custom_components.midea_ac.config_flow.Discover.discover_single") as discover,
        patch("custom_components.midea_ac.config_flow.Discover.connect") as cloud,
    ):
        result = await flow.async_configure(flow_id, {"backup_text": json.dumps(mock_record)})
        assert result["step_id"] == "confirm_backup"
        assert mock_record["key"] not in str(result)
        discover.assert_not_called()
        ac = MagicMock(id=456, ip="192.168.0.51", port=6444, version=3,
                       type=DeviceType.AIR_CONDITIONER, online=True, supported=True,
                       token=mock_record["token"], key=mock_record["key"])
        ac.authenticate = AsyncMock()
        ac.refresh = AsyncMock()
        discover.return_value = ac
        result = await flow.async_configure(flow_id, {CONF_HOST: ac.ip})
        assert result["errors"]["base"] == "backup_mismatch"
        ac.authenticate.assert_not_awaited()
        ac.id = mock_record["device_id"]
        result = await flow.async_configure(flow_id, {CONF_HOST: ac.ip})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        ac.authenticate.assert_awaited_once_with(
            mock_record["token"], mock_record["key"])
        ac.refresh.assert_awaited_once()
        assert result["data"][CONF_HOST] == ac.ip
        assert result["data"][CONF_KEY] == mock_record["key"]
        assert result["data"][CONF_TOKEN] == mock_record["token"]
        assert "backup_text" not in result["data"]
        assert "backup_file" not in result["data"]
        assert discover.call_args.kwargs["auto_connect"] is False
        cloud.assert_not_called()


@pytest.mark.parametrize("two_sources", [False, True])
async def test_backup_upload(hass: HomeAssistant, tmp_path, two_sources: bool) -> None:
    """Always release the selected file without returning its contents to the UI."""
    import json
    from uuid import uuid4

    record = {
        "device_id": 23, "type": 172, "protocol": 3, "ip_address": "192.168.1.42",
        "port": 6444, "token": "cd" * 64, "key": "12" * 32,
    }
    path = tmp_path / "23.json"
    payload = json.dumps(record)
    await hass.async_add_executor_job(path.write_text, payload)
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    flow_id = result["flow_id"]
    await flow.async_configure(flow_id, {"next_step_id": "lan_backup"})
    data = {"backup_file": uuid4().hex}
    if two_sources:
        data["backup_text"] = payload
    with patch("custom_components.midea_ac.config_flow.process_uploaded_file") as upload:
        upload.return_value.__enter__.return_value = path
        result = await flow.async_configure(flow_id, data)
        upload.return_value.__exit__.assert_called_once()
    assert record["token"] not in str(result)
    assert record["key"] not in str(result)
    if two_sources:
        assert result["errors"]["base"] == "invalid_backup"
    else:
        assert result["step_id"] == "confirm_backup"
        assert result["description_placeholders"]["device_id"] == "23"
    flow.async_abort(flow_id)


@pytest.mark.parametrize(
    ("stage", "cause", "code"),
    [
        ("discover", OSError, "backup_discovery"),
        ("discover", None, "backup_no_reply"),
        ("authenticate", ConnectionRefusedError, "backup_refused"),
        ("authenticate", TimeoutError, "backup_timeout"),
        ("authenticate", ConnectionResetError, "backup_network"),
        ("authenticate", None, "backup_auth"),
        ("authenticate", ValueError, "backup_protocol"),
        ("refresh", TimeoutError, "backup_status"),
        ("refresh", None, "backup_status"),
    ],
)
async def test_backup_error_codes(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, stage, cause, code
) -> None:
    """Separate connection stages and never show the exception payload."""
    import json

    host = "192.168.10.50"
    record = {
        "device_id": 123, "type": 172, "protocol": 3, "ip_address": host,
        "port": 6444, "token": "ab" * 64, "key": "de" * 32,
    }
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    flow_id = result["flow_id"]
    await flow.async_configure(flow_id, {"next_step_id": "lan_backup"})
    await flow.async_configure(flow_id, {"backup_text": json.dumps(record)})
    ac = MagicMock(
        id=123, ip=host, port=6444, version=3, online=False,
        type=DeviceType.AIR_CONDITIONER, authenticate=AsyncMock(), refresh=AsyncMock(),
    )
    with patch("custom_components.midea_ac.config_flow.Discover.discover_single") as discover:
        discover.return_value = ac
        if stage == "discover":
            discover.return_value = None
            if cause:
                discover.side_effect = cause(record["key"])
        elif stage == "authenticate":
            error = AuthenticationError(record["key"])
            if cause is ValueError:
                error = ValueError(record["key"])
            elif cause:
                error.__cause__ = ProtocolError(record["key"])
                error.__cause__.__cause__ = cause(record["token"])
            ac.authenticate.side_effect = error
        elif cause:
            ac.refresh.side_effect = cause(record["token"])
        caplog.clear()
        result = await flow.async_configure(flow_id, {CONF_HOST: host})
        assert result["errors"]["base"] == code
        assert result["step_id"] == "confirm_backup"
        assert f"Local Midea AC import failed ({code})" in caplog.text
        assert record["token"] not in caplog.text + str(result)
        assert record["key"] not in caplog.text + str(result)
        if stage != "refresh":
            ac.refresh.assert_not_awaited()
        if stage == "discover":
            ac.authenticate.assert_not_awaited()
    flow.async_abort(flow_id)
