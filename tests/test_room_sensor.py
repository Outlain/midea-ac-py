"""Room sensor behavior with fake HA states and a simulated AC."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock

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
            apply=AsyncMock(), target_temperature=21,
        )

        async def activate(value):
            self.ac.follow_me = True
        self.send = self.ac.send_follow_me_temperature = AsyncMock(
            side_effect=activate)
        self.states = {"sensor.room": sample()}
        self.hass = SimpleNamespace(states=self.states)
        self.options = {CONF_ROOM: "sensor.room", CONF_AUTO: True}
        self.room = RoomSensor(self.hass, self.ac, self.options, START)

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
