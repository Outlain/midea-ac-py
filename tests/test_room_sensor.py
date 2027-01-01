"""Room sensor behavior with fake HA states and a simulated AC."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from custom_components.midea_ac.room_sensor import (CONF_AUTO, CONF_ROOM,
                                                    CONF_SEEN, CONF_STALE,
                                                    INTERVAL, RoomSensor,
                                                    read_room)

START = datetime(2027, 1, 1, tzinfo=UTC)
AGE = timedelta(minutes=30)


def sample(value="75.9", unit="°F", at=START, restored=False):
    return SimpleNamespace(
        state=value, last_reported=at,
        attributes={"unit_of_measurement": unit, "restored": restored},
    )


class TestReading(TestCase):
    def test_conversion(self):
        self.assertEqual(read_room(sample(), START, AGE)[0], 24.5)
        self.assertEqual(read_room(sample("21.6", "°C"), START, AGE)[0], 21.5)
        self.assertEqual(read_room(sample("50"), START, AGE)[0], 10)
        self.assertEqual(read_room(sample("95"), START, AGE)[0], 35)

    def test_bad_readings(self):
        for value in ("unknown", "unavailable", "NaN", "-inf", "inf", "", "49", "96", None):
            with self.subTest(value=value):
                self.assertIsNone(read_room(sample(value), START, AGE)[0])
        for state in (None, sample(unit="K"), sample(restored=True),
                      sample(at=START - AGE), sample(at=START + INTERVAL)):
            with self.subTest(state=state):
                self.assertIsNone(read_room(state, START, AGE)[0])

    def test_last_seen(self):
        for seen in (None, sample("unknown"), sample("unavailable"),
                     sample(START.replace(tzinfo=None).isoformat()),
                     sample((START - AGE).isoformat()),
                     sample((START + AGE).isoformat()),
                     sample(START.isoformat(), restored=True)):
            with self.subTest(seen=seen):
                result = read_room(sample(), START, AGE,
                                   seen, require_seen=True)
                self.assertIsNone(result[0])
        fresh = sample(START.isoformat())
        result = read_room(sample(), START, AGE, fresh, require_seen=True)
        self.assertEqual(result[0], 24.5)


class TestRoomSensor(IsolatedAsyncioTestCase):
    def setUp(self):
        self.ac = SimpleNamespace(
            online=True, power_state=True, operational_mode="cool",
            OperationalMode=SimpleNamespace(COOL="cool"), follow_me=False,
            apply=AsyncMock(), target_temperature=21, indoor_temperature=17,
        )

        async def activate(value):
            self.ac.follow_me = True
        self.send = self.ac.send_follow_me_temperature = AsyncMock(
            side_effect=activate)
        self.states = {"sensor.room": sample()}
        self.hass = SimpleNamespace(states=self.states)
        self.options = {CONF_ROOM: "sensor.room", CONF_AUTO: True}
        self.room = RoomSensor(self.hass, self.ac, self.options, START)

    def test_simulated_temperature_limits(self):
        self.assertFalse(self.room.use_test_temperature)
        self.assertEqual(self.room.test_temperature_f, 80)
        for value in (50, 95):
            self.room.test_temperature_f = value
            self.assertEqual(self.room.test_temperature_f, value)
        for value in (49.9, 95.1, float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.room.test_temperature_f = value

    @patch("custom_components.midea_ac.room_sensor.send_standard_follow_me")
    async def test_one_shot_temperature_both_commands(self, standard):
        standard.return_value = SimpleNamespace(
            indoor_temperature=17, follow_me=False)
        room = RoomSensor(self.hass, self.ac, {
                          CONF_ROOM: "sensor.room"}, START)
        for alternate in (True, False):
            room.use_test_temperature = True
            self.assertFalse(await room.update(START))
            self.assertTrue(await room.update(START, test=True, standard=alternate))
            self.assertFalse(room.use_test_temperature)
            self.assertEqual(
                room.attributes["last_attempt_source"], "Test temperature")
            self.assertEqual(room.attributes["requested_test_f"], 80)
        standard.assert_awaited_once_with(self.ac, 26.5)
        self.send.assert_awaited_once_with(26.5)
        self.assertTrue(await room.update(START + INTERVAL, test=True))
        self.send.assert_awaited_with(24.5)
        self.assertEqual(room.attributes["last_attempt_source"], "sensor.room")
        self.assertEqual(self.ac.target_temperature, 21)
        self.ac.apply.assert_not_awaited()

    async def test_one_shot_timeout_and_automatic_isolation(self):
        room = RoomSensor(self.hass, self.ac, {
                          CONF_ROOM: "sensor.room"}, START)
        room.test_temperature_f = 77
        room.use_test_temperature = True
        self.send.side_effect = TimeoutError()
        self.assertFalse(await room.update(START, test=True))
        self.send.assert_awaited_once_with(25)
        self.assertFalse(room.use_test_temperature)
        self.send.side_effect = None
        self.room.use_test_temperature = True
        self.assertTrue(await self.room.update(START))
        self.send.assert_awaited_with(24.5)
        self.assertEqual(self.send.await_count, 2)

    async def test_manual_test_sends_only_once(self):
        room = RoomSensor(
            self.hass, self.ac, {CONF_ROOM: "sensor.room"}, START
        )
        self.assertFalse(await room.update(START))
        self.send.assert_not_awaited()
        self.assertTrue(await room.update(START, test=True))
        self.assertFalse(await room.update(START + INTERVAL))
        self.send.assert_awaited_once_with(24.5)
        self.ac.follow_me = False
        await room.update(START + INTERVAL * 3)
        self.assertEqual(room.status, "AC reports Follow Me off")
        self.ac.apply.assert_not_awaited()

    @patch("custom_components.midea_ac.room_sensor.send_standard_follow_me")
    async def test_standard_snapshots_and_one_shot(self, standard):
        room = RoomSensor(self.hass, self.ac, {
                          CONF_ROOM: "sensor.room"}, START)
        standard.return_value = SimpleNamespace(
            indoor_temperature=24.5, follow_me=False)
        self.assertTrue(await room.update(START, test=True, standard=True))
        self.assertEqual(room.status, "Sent, Follow Me unconfirmed")
        self.assertEqual(room.attributes["indoor_before_f"], 62.6)
        self.assertEqual(room.attributes["last_attempt_fahrenheit"], 76.1)
        self.assertEqual(room.attributes["indoor_reply_f"], 76.1)
        self.assertFalse(room.attributes["follow_me_reply"])
        self.assertEqual(self.ac.indoor_temperature, 17)
        self.ac.online = False
        await room.update(START + timedelta(seconds=15))
        self.assertIsNone(room.attributes["next_poll_utc"])
        self.ac.online = True
        self.ac.indoor_temperature = 18
        await room.update(START + timedelta(seconds=30))
        self.ac.indoor_temperature = 19
        await room.update(START + INTERVAL)
        self.assertEqual(room.attributes["indoor_next_poll_f"], 64.4)
        self.assertFalse(room.attributes["follow_me_next_poll"])
        standard.assert_awaited_once_with(self.ac, 24.5)
        self.send.assert_not_awaited()
        self.ac.apply.assert_not_awaited()
        self.assertEqual(self.ac.target_temperature, 21)
        self.assertTrue(await room.update(START + INTERVAL, test=True))
        self.assertEqual(room.attributes["last_command"], "Default")
        self.assertIsNone(room.attributes["indoor_next_poll_f"])

    @patch("custom_components.midea_ac.room_sensor.send_standard_follow_me")
    async def test_standard_gates(self, standard):
        room = RoomSensor(self.hass, self.ac, {
                          CONF_ROOM: "sensor.room"}, START)
        self.assertFalse(await self.room.update(START, test=True, standard=True))
        self.assertFalse(await self.room.update(START, standard=True))
        self.assertFalse(await room.update(START, standard=True))
        self.ac.operational_mode = "fan"
        self.assertFalse(await room.update(START, test=True, standard=True))
        self.ac.operational_mode = "cool"
        self.assertFalse(await room.update(START + AGE, test=True, standard=True))
        self.states.clear()
        self.assertFalse(await room.update(START, test=True, standard=True))
        standard.assert_not_awaited()
        self.send.assert_not_awaited()
        self.ac.apply.assert_not_awaited()

    @patch("custom_components.midea_ac.room_sensor.send_standard_follow_me")
    async def test_standard_failures_clear_reply_and_do_not_retry(self, standard):
        room = RoomSensor(self.hass, self.ac, {
                          CONF_ROOM: "sensor.room"}, START)
        standard.side_effect = [SimpleNamespace(indoor_temperature=18, follow_me=False),
                                TimeoutError(), None, OSError()]
        self.assertTrue(await room.update(START, test=True, standard=True))
        for i, result in enumerate(("No AC response", "No valid state reply", "Send failed"), 1):
            now = START + i * INTERVAL
            self.assertFalse(await room.update(now, test=True, standard=True))
            self.assertTrue(self.ac.online)
            self.assertIsNone(room.attributes["indoor_reply_f"])
            self.assertIsNone(room.attributes["follow_me_reply"])
            await room.update(now + timedelta(seconds=15))
            self.assertEqual(room.status, result)
            self.assertEqual(room.attributes["indoor_next_poll_f"], 62.6)
        self.assertEqual(standard.await_count, 4)
        self.send.assert_not_awaited()
        self.ac.apply.assert_not_awaited()

    @patch("custom_components.midea_ac.room_sensor.send_standard_follow_me")
    async def test_standard_only_releases_newly_observed_follow_me(self, standard):
        standard.return_value = SimpleNamespace(
            indoor_temperature=24.5, follow_me=True)
        for already_on in (True, False):
            self.states["sensor.room"] = sample()
            self.ac.follow_me = already_on
            room = RoomSensor(self.hass, self.ac, {
                              CONF_ROOM: "sensor.room"}, START)
            self.assertTrue(await room.update(START, test=True, standard=True))
            self.assertEqual(room.status, "Follow Me reported on")
            self.assertEqual(room.owns_follow_me, not already_on)
            self.assertEqual(self.ac.follow_me, already_on)
            self.ac.apply.assert_not_awaited()
            self.ac.follow_me = True
            self.states.clear()
            await room.update(START + INTERVAL)
            self.assertEqual(self.ac.apply.await_count, int(not already_on))
        self.assertEqual(self.ac.target_temperature, 21)

    async def test_renew_without_setpoint_change(self):
        self.assertFalse(await self.room.update(START, test=True))
        self.assertTrue(await self.room.update(START))
        self.assertFalse(await self.room.update(START + timedelta(seconds=179)))
        self.assertTrue(await self.room.update(START + INTERVAL))
        self.assertEqual(self.send.await_count, 2)
        self.ac.apply.assert_not_awaited()
        self.assertEqual(self.ac.target_temperature, 21)

    async def test_wait_after_reload(self):
        self.states["sensor.room"] = sample(at=START - timedelta(seconds=1))
        self.assertFalse(await self.room.update(START))
        self.assertEqual(self.room.status, "Waiting for a fresh reading")
        self.states["sensor.room"] = sample(at=START + INTERVAL)
        self.assertTrue(await self.room.update(START + INTERVAL))

    async def test_no_control_outside_cool(self):
        for flag, value in (("online", False), ("power_state", False),
                            ("operational_mode", "heat"), ("operational_mode", "fan")):
            old = getattr(self.ac, flag)
            setattr(self.ac, flag, value)
            self.assertFalse(await self.room.update(START))
            self.assertFalse(await self.room.update(START, test=True))
            setattr(self.ac, flag, old)
        self.send.assert_not_awaited()
        self.ac.apply.assert_not_awaited()

    async def test_drop_and_recovery(self):
        await self.room.update(START)
        self.states["sensor.room"] = sample("unavailable")
        await self.room.update(START + timedelta(seconds=15))
        await self.room.update(START + INTERVAL)
        self.ac.apply.assert_awaited_once()
        self.assertFalse(self.ac.follow_me)
        self.assertTrue(self.ac.power_state)
        self.assertEqual(self.ac.target_temperature, 21)
        self.assertEqual(self.room.status, "Sensor unavailable")
        self.states["sensor.room"] = sample("77", at=START + INTERVAL * 2)
        await self.room.update(START + INTERVAL * 2)
        self.send.assert_awaited_with(25)
        self.assertEqual(self.send.await_count, 2)

    async def test_recovery_before_next_report(self):
        await self.room.update(START)
        self.states.clear()
        await self.room.update(START + timedelta(seconds=15))
        self.states["sensor.room"] = sample(at=START + timedelta(seconds=25))
        await self.room.update(START + timedelta(seconds=30))
        self.assertEqual(self.room.status, "Waiting for next report")
        self.assertFalse(self.room.owns_follow_me)
        self.send.assert_awaited_once()
        self.assertTrue(await self.room.update(START + INTERVAL))

    async def test_last_seen_gate(self):
        room = RoomSensor(self.hass, self.ac, self.options |
                          {CONF_SEEN: "sensor.seen"}, START)
        self.assertFalse(await room.update(START))
        self.states["sensor.seen"] = sample(START.isoformat())
        self.assertTrue(await room.update(START))
        self.states["sensor.room"] = sample(at=START + AGE)
        self.assertFalse(await room.update(START + AGE))
        self.assertEqual(room.status, "Stale last seen")
        self.ac.apply.assert_awaited_once()

    async def test_stale_custom_timeout(self):
        room = RoomSensor(self.hass, self.ac, self.options |
                          {CONF_STALE: 5}, START)
        await room.update(START)
        await room.update(START + timedelta(minutes=5))
        self.assertEqual(room.status, "Stale temperature")
        self.ac.apply.assert_awaited_once()

    async def test_no_unrelated_release(self):
        self.ac.follow_me = True
        await self.room.update(START)
        self.states.clear()
        await self.room.update(START + INTERVAL)
        self.ac.apply.assert_not_awaited()

    async def test_turned_off_while_active(self):
        await self.room.update(START)
        self.ac.power_state = False
        self.states.clear()
        await self.room.update(START + INTERVAL)
        await self.room.release()
        self.ac.apply.assert_not_awaited()

    async def test_send_errors_and_unconfirmed_devices(self):
        self.send.side_effect = TimeoutError()
        self.assertFalse(await self.room.update(START))
        self.assertEqual(self.room.status, "Send failed")
        self.send.side_effect = None
        await self.room.update(START + timedelta(seconds=20))
        self.send.assert_awaited_once()
        self.assertTrue(await self.room.update(START + INTERVAL))
        self.assertEqual(self.room.status, "Sent, Follow Me unconfirmed")
        self.assertFalse(self.room.owns_follow_me)

    async def test_offline_during_report(self):
        async def lost(value):
            self.ac.online = False
        self.send.side_effect = lost
        self.assertFalse(await self.room.update(START))
        self.assertEqual(self.room.status, "No AC response")

    async def test_release_failure_leaves_timeout(self):
        await self.room.update(START)
        self.ac.apply.side_effect = TimeoutError()
        self.states.clear()
        await self.room.update(START + INTERVAL)
        self.assertEqual(
            self.room.attributes["fallback"], "Waiting for AC timeout")
        await self.room.update(START + 2 * INTERVAL)
        self.ac.apply.assert_awaited_once()
