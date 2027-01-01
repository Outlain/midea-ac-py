"""Exercise the alternate Follow Me query with real msmart frames, offline."""
from unittest import IsolatedAsyncioTestCase
from unittest.mock import ANY, AsyncMock

from msmart.const import FrameType
from msmart.device import AirConditioner
from msmart.device.AC.command import (Command, GetStateCommand, Response,
                                      StateResponse)

from custom_components.midea_ac.standard_follow_me import \
    send_standard_follow_me


class TestStandardFollowMe(IsolatedAsyncioTestCase):
    def setUp(self):
        self.device = AirConditioner("192.0.2.1", 123, 6444, version=3)
        self.send = self.device._lan.send = AsyncMock(return_value=[])

    async def test_query_frame(self):
        query = GetStateCommand().tobytes()
        for temperature, encoded in ((10, 70), (19.5, 89), (35, 120)):
            with self.subTest(temperature=temperature):
                self.send.reset_mock()
                await send_standard_follow_me(self.device, temperature)
                self.send.assert_awaited_once_with(ANY, retries=1)
                frame = self.send.await_args.args[0]
                self.assertIsInstance(frame, bytes)
                # Verify frame checksum and payload CRC.
                Response.construct(frame)
                # Exclude message ID and checksums.
                expected = bytearray(query[10:-3])
                expected[4:6] = bytes((1, encoded))
                self.assertEqual(frame[:10], query[:10])
                self.assertEqual(frame[10:-3], expected)

    async def test_bad_temperature_never_sent(self):
        for value in (9.5, 35.5, 19.25, float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                await send_standard_follow_me(self.device, value)
        self.send.assert_not_called()

    async def test_state_reply(self):
        payload = bytearray(32)
        payload[:3] = bytes((0xC0, 1, 0x45))  # State, powered on, cooling.
        payload[8] = 0x80  # Follow Me
        payload[11] = 89  # Indoor temperature 19.5 °C
        self.send.return_value = [Command(FrameType.QUERY).tobytes(payload)]
        state = await send_standard_follow_me(self.device, 19.5)
        self.assertIsInstance(state, StateResponse)
        self.assertTrue(state.follow_me)
        self.assertEqual(state.indoor_temperature, 19.5)

    async def test_no_valid_state(self):
        payload = bytes([0xC0]) + bytes(31)
        unsolicited = Command(FrameType.REPORT).tobytes(payload)
        truncated = Command(FrameType.QUERY).tobytes(payload[:4])
        damaged = bytearray(Command(FrameType.QUERY).tobytes(payload))
        damaged[-1] ^= 1
        for replies in ([], [b"\x00"], [GetStateCommand().tobytes()],
                        [unsolicited, truncated, bytes(damaged)]):
            with self.subTest(replies=replies):
                self.send.return_value = replies
                self.assertIsNone(await send_standard_follow_me(self.device, 19.5))

    async def test_timeout_propagates(self):
        self.send.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            await send_standard_follow_me(self.device, 19.5)
        self.send.assert_awaited_once_with(ANY, retries=1)
