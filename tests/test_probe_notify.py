"""Exercise verification notifications without contacting any phone."""
import sys
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from custom_components.midea_ac.probe_notify import (CONF_SUCCESS_NOTIFY,
                                                     mobile_services,
                                                     notify_success)


class TestSuccessNotifications(IsolatedAsyncioTestCase):
    def setUp(self):
        self.create = Mock()
        self.enterContext(patch.dict(sys.modules, {
            "homeassistant.components.persistent_notification":
                SimpleNamespace(async_create=self.create),
        }))
        self.services = {
            name: object() for name in (
                "mobile_app_tablet", "mobile_app_phone", "mobile_app",
                "notify", "send_message", "mobile_app_", "mobile_app_bad.name",
            )
        }
        self.send = AsyncMock()
        self.hass = SimpleNamespace(services=SimpleNamespace(
            async_services_for_domain=Mock(return_value=self.services),
            async_call=self.send,
        ))
        self.case = {"case": "0x81 / enable / pair", "encoded_f": 79.7,
                     "requested_f": 80, "private": "excluded"}
        self.options = {CONF_SUCCESS_NOTIFY: "notify.mobile_app_phone"}

    async def test_default_local_only(self):
        result = await notify_success(self.hass, "entry", {}, self.case)
        self.assertEqual(
            result, {"home_assistant": "created", "mobile": "disabled"})
        self.create.assert_called_once()
        self.assertEqual(self.create.call_args.kwargs["notification_id"],
                         "midea_ac_follow_me_entry")
        self.send.assert_not_awaited()

    async def test_selected_phone_only(self):
        self.assertEqual(mobile_services(self.hass), [
            "notify.mobile_app_phone", "notify.mobile_app_tablet"])
        result = await notify_success(self.hass, "entry", self.options, self.case)
        self.create.assert_called_once()
        self.send.assert_awaited_once()
        self.assertEqual(
            self.send.await_args.args[:2], ("notify", "mobile_app_phone"))
        self.assertTrue(self.send.await_args.kwargs["blocking"])
        message = self.send.await_args.args[2]["message"]
        self.assertEqual(message, self.create.call_args.args[1])
        self.assertIn("0x81 / enable / pair", message)
        self.assertIn("79.7 °F", message)
        self.assertNotIn("excluded", message)
        self.assertEqual(
            result, {"home_assistant": "created", "mobile": "requested"})

    async def test_missing_and_untrusted_targets_never_broadcast(self):
        del self.services["mobile_app_phone"]
        for target in ("notify.mobile_app_phone", "notify.mobile_app", "notify.notify",
                       "notify.send_message", "notify.mobile_app_bad.name", "other.mobile_app_tablet"):
            result = await notify_success(self.hass, "entry", {CONF_SUCCESS_NOTIFY: target}, self.case)
            self.assertEqual(
                result, {"home_assistant": "created", "mobile": "unavailable"})
        self.send.assert_not_awaited()

    async def test_phone_timeout_keeps_local_notice(self):
        self.send.side_effect = TimeoutError("sensitive")
        with self.assertLogs("custom_components.midea_ac.probe_notify", "WARNING") as logs:
            result = await notify_success(self.hass, "entry", self.options, self.case)
        self.assertNotIn("sensitive", str(logs.output))
        self.assertEqual(
            result, {"home_assistant": "created", "mobile": "failed"})
        self.send.assert_awaited_once()

    async def test_local_error_does_not_block_phone(self):
        self.create.side_effect = RuntimeError("sensitive")
        with self.assertLogs("custom_components.midea_ac.probe_notify", "WARNING") as logs:
            result = await notify_success(self.hass, "entry", self.options, self.case)
        self.assertNotIn("sensitive", str(logs.output))
        self.assertEqual(
            result, {"home_assistant": "failed", "mobile": "requested"})
        self.send.assert_awaited_once()
