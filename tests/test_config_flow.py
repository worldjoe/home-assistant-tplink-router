import asyncio
import inspect
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.data_entry_flow import AbortFlow

from custom_components.tplink_router.config_flow import ConfigFlow, OptionsFlow
from custom_components.tplink_router.const import (
    CONF_CLIENT_CLASS,
    CONF_PARENTAL_EXCLUDED_MACS,
    CONF_SUPPORT_DHCP_RESERVATIONS,
    CONF_SUPPORT_MESH_CLIENTS,
    CONF_SUPPORT_SERVING_CELLS,
    CONF_SUPPORT_TRACKER,
    CONF_SUPPORT_VPN,
    CONF_TRACKER_AS_DEVICE,
)
from custom_components.tplink_router.coordinator import TPLinkRouterCoordinator
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)


class FakeHass:
    def __init__(self):
        self.data = {}

    async def async_add_executor_job(self, fn, *args):
        return fn(*args)


def _user_input(**overrides):
    data = {
        CONF_HOST: "http://192.168.0.1",
        CONF_USERNAME: "admin",
        CONF_PASSWORD: "secret",
        CONF_SCAN_INTERVAL: 30,
        CONF_VERIFY_SSL: False,
    }
    data.update(overrides)
    return data


def _flow():
    flow = ConfigFlow()
    flow.hass = FakeHass()
    return flow


def test_user_step_shows_form_without_input():
    flow = _flow()
    result = asyncio.run(flow.async_step_user())
    assert result["type"] == "form"
    assert result["step_id"] == "user"
    schema_keys = [
        key.schema if hasattr(key, "schema") else key
        for key in result["data_schema"].schema
    ]
    assert CONF_USERNAME in schema_keys
    assert schema_keys.index(CONF_USERNAME) < schema_keys.index(CONF_PASSWORD)
    assert CONF_SUPPORT_VPN not in result["data_schema"].schema


def test_user_step_success_validates_then_shows_custom():
    flow = _flow()
    router = Mock()
    router.__class__.__name__ = "MockRouter"
    status = SimpleNamespace(lan_macaddr="AA:BB:CC:DD:EE:FF")

    with patch.object(
        TPLinkRouterCoordinator, "get_client", new_callable=AsyncMock, return_value=router
    ), patch.object(
        TPLinkRouterCoordinator, "request", return_value=status
    ), patch.object(
        flow, "async_set_unique_id", new_callable=AsyncMock
    ) as set_uid, patch.object(
        flow, "_abort_if_unique_id_configured"
    ) as abort:
        result = asyncio.run(flow.async_step_user(_user_input()))

    set_uid.assert_awaited_once_with("aa:bb:cc:dd:ee:ff")
    abort.assert_called_once()
    assert result["type"] == "form"
    assert result["step_id"] == "custom"
    assert flow.data_initial[CONF_CLIENT_CLASS] == "MockRouter"
    schema_keys = {
        key.schema if hasattr(key, "schema") else key
        for key in result["data_schema"].schema
    }
    assert CONF_SUPPORT_VPN in schema_keys
    assert CONF_TRACKER_AS_DEVICE in schema_keys
    assert CONF_SUPPORT_MESH_CLIENTS in schema_keys
    assert CONF_SUPPORT_DHCP_RESERVATIONS in schema_keys
    assert CONF_SUPPORT_SERVING_CELLS in schema_keys


def test_user_step_connection_error_stays_on_user(caplog):
    flow = _flow()
    with patch.object(
        TPLinkRouterCoordinator,
        "get_client",
        new_callable=AsyncMock,
        side_effect=Exception("Cannot authorize!"),
    ):
        with caplog.at_level(logging.ERROR):
            result = asyncio.run(flow.async_step_user(_user_input()))

    assert result["type"] == "form"
    assert result["step_id"] == "user"
    assert result["errors"]["base"] == "Cannot authorize!"
    assert "TplinkRouter Integration Exception" in caplog.text


def test_user_step_abort_flow_is_not_swallowed():
    flow = _flow()
    router = Mock()
    router.__class__.__name__ = "MockRouter"
    status = SimpleNamespace(lan_macaddr="AA:BB:CC:DD:EE:FF")

    with patch.object(
        TPLinkRouterCoordinator, "get_client", new_callable=AsyncMock, return_value=router
    ), patch.object(
        TPLinkRouterCoordinator, "request", return_value=status
    ), patch.object(
        flow, "async_set_unique_id", new_callable=AsyncMock
    ), patch.object(
        flow,
        "_abort_if_unique_id_configured",
        side_effect=AbortFlow("already_configured"),
    ):
        with pytest.raises(AbortFlow):
            asyncio.run(flow.async_step_user(_user_input()))


def test_custom_step_creates_entry_with_merged_options():
    flow = _flow()
    flow.data_initial = {
        **_user_input(),
        CONF_CLIENT_CLASS: "MockRouter",
    }
    result = asyncio.run(
        flow.async_step_custom(
            {
                CONF_SUPPORT_VPN: False,
                CONF_SUPPORT_TRACKER: False,
                CONF_TRACKER_AS_DEVICE: True,
                CONF_SUPPORT_MESH_CLIENTS: True,
                CONF_SUPPORT_DHCP_RESERVATIONS: False,
                CONF_SUPPORT_SERVING_CELLS: False,
            }
        )
    )
    assert result["type"] == "create_entry"
    assert result["title"] == "http://192.168.0.1"
    assert result["data"][CONF_SUPPORT_VPN] is False
    assert result["data"][CONF_SUPPORT_TRACKER] is False
    assert result["data"][CONF_TRACKER_AS_DEVICE] is True
    assert result["data"][CONF_SUPPORT_MESH_CLIENTS] is True
    assert result["data"][CONF_SUPPORT_DHCP_RESERVATIONS] is False
    assert result["data"][CONF_SUPPORT_SERVING_CELLS] is False
    assert result["data"][CONF_CLIENT_CLASS] == "MockRouter"


def test_options_flow_reads_mesh_clients_default_from_entry_data():
    """OptionsFlow must use data.get(...), not ConfigFlow's data_initial (AttributeError)."""
    source = inspect.getsource(OptionsFlow.async_step_init)
    assert "data.get(CONF_SUPPORT_MESH_CLIENTS" in source
    assert "self.data_initial.get(CONF_SUPPORT_MESH_CLIENTS" not in source


def test_exclusion_fields_and_validation_on_setup_and_options():
    flow = _flow()
    flow.data_initial = _user_input()
    custom = asyncio.run(flow.async_step_custom())["data_schema"]
    entry = Mock()
    entry.data = {**_user_input(), CONF_PARENTAL_EXCLUDED_MACS: "aa:bb:cc:dd:ee:02"}
    entry.options = {}
    with patch("homeassistant.config_entries.report_usage"):
        options_flow = OptionsFlow(entry)
    options_flow.hass = FakeHass()
    options_flow.hass.config_entries = Mock()
    options_flow.hass.config_entries.async_get_known_entry.return_value = entry
    options_flow.handler = "entry-1"
    options = asyncio.run(options_flow.async_step_init())["data_schema"]

    custom_input = {
        CONF_SUPPORT_VPN: True,
        CONF_SUPPORT_TRACKER: True,
        CONF_TRACKER_AS_DEVICE: False,
        CONF_SUPPORT_MESH_CLIENTS: False,
        CONF_SUPPORT_DHCP_RESERVATIONS: True,
        CONF_SUPPORT_SERVING_CELLS: False,
    }
    assert CONF_PARENTAL_EXCLUDED_MACS not in custom(custom_input)
    assert CONF_PARENTAL_EXCLUDED_MACS not in options(_user_input())
    options_key = next(
        key for key in options.schema if key.schema == CONF_PARENTAL_EXCLUDED_MACS
    )
    assert options_key.description["suggested_value"] == "aa:bb:cc:dd:ee:02"
    for schema, data in ((custom, custom_input), (options, _user_input())):
        assert schema({**data, CONF_PARENTAL_EXCLUDED_MACS: ""})[CONF_PARENTAL_EXCLUDED_MACS] == ""
        assert schema({**data, CONF_PARENTAL_EXCLUDED_MACS: "aabbccddee02, AA-BB-CC-DD-EE-03"})
    for step, data in (
        (flow.async_step_custom, custom_input),
        (options_flow.async_step_init, _user_input()),
    ):
        result = asyncio.run(step({**data, CONF_PARENTAL_EXCLUDED_MACS: "aa:bb:cc:dd:ee:02, invalid"}))
        assert result["type"] == "form"
        assert result["errors"][CONF_PARENTAL_EXCLUDED_MACS] == "invalid_mac"
        key = next(
            key for key in result["data_schema"].schema
            if key.schema == CONF_PARENTAL_EXCLUDED_MACS
        )
        assert key.description["suggested_value"] == "aa:bb:cc:dd:ee:02, invalid"

    router = Mock()
    options_flow.hass.async_add_executor_job = AsyncMock()
    custom_result = asyncio.run(flow.async_step_custom({
        **custom_input, CONF_PARENTAL_EXCLUDED_MACS: "aa:bb:cc:dd:ee:02"
    }))
    assert custom_result["data"][CONF_PARENTAL_EXCLUDED_MACS] == "aa:bb:cc:dd:ee:02"
    with patch.object(
        TPLinkRouterCoordinator, "get_client", new_callable=AsyncMock, return_value=router
    ):
        saved = asyncio.run(options_flow.async_step_init({
            **_user_input(), CONF_PARENTAL_EXCLUDED_MACS: "aa:bb:cc:dd:ee:03"
        }))
        result = asyncio.run(options_flow.async_step_init(options(_user_input())))
    assert saved["data"][CONF_PARENTAL_EXCLUDED_MACS] == "aa:bb:cc:dd:ee:03"
    assert result["type"] == "create_entry"
    assert CONF_PARENTAL_EXCLUDED_MACS not in result["data"]
    assert options_flow.hass.config_entries.async_update_entry.call_args_list == [
        ((entry,), {"data": saved["data"]}),
        ((entry,), {"data": result["data"]}),
    ]
