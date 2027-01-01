"""Native command bytes, reply windows, failure paths and state preservation."""
import asyncio
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from msmart.const import FrameType
from msmart.device import AirConditioner
from msmart.device.AC.command import Command, GetStateCommand, Response

from custom_components.midea_ac import probe_transport as transport


def state_frame(kind=FrameType.QUERY, *, active=False, target=21, fahrenheit=True):
    payload = bytearray(32)
    payload[:4] = bytes((0xC0, 1, 0x40 | (target - 16), 67))
    payload[7] = 0x0C
    payload[8] = 0x20 | (0x80 if active else 0)
    payload[9] = 0x10 | 0x20
    payload[10] = 0x01 | (0x04 if fahrenheit else 0)
    payload[11] = 110 if active else 90
    payload[19] = 48
    return Command(kind).tobytes(payload)


class TestBurst(IsolatedAsyncioTestCase):
    def setUp(self):
        self.device = AirConditioner("192.0.2.1", 123, 6444, version=3)
        self.device.sound = False
        self.device.target_temperature = 21
        self.events = []
        self.clock = 42.0
        self.writes = []
        self.queued = []
        self.protocol = SimpleNamespace(
            alive=True, authenticated=True, write=self.writes.append)
        self.device._lan = self.lan = SimpleNamespace(
            _alive=True, _protocol=self.protocol,
            _read=self.read, _read_available=self.read_available,
            _disconnect=Mock(), send=AsyncMock(return_value=[]))
        codec = self.enterContext(
            patch.object(transport.msmart_lan, "_Packet", create=True))
        codec.encode.side_effect = lambda device_id, frame: frame
        self.enterContext(patch.object(
            transport, "monotonic", lambda: self.clock))
        self.enterContext(patch.object(transport, "asyncio", SimpleNamespace(
            sleep=self.sleep, CancelledError=asyncio.CancelledError)))

    async def read_available(self):
        while self.queued:
            yield self.queued.pop(0)

    async def read(self, *, timeout):
        if not self.events or self.events[0][0] > timeout:
            if self.events:
                self.events[0][0] -= timeout
            self.clock += timeout
            raise TimeoutError
        elapsed, event = self.events.pop(0)
        self.clock += elapsed
        if isinstance(event, BaseException):
            raise event
        return event

    async def sleep(self, delay):
        self.clock += delay

    async def burst(self, variant="0x81", temperature=30, **kwargs):
        args = dict(enable=False, paired=False, enable_delay=0.7,
                    pair_delay=1.16, should_stop=lambda: False,
                    state=Response.construct(state_frame()))
        args.update(kwargs)
        return await transport.run_burst(self.device, variant, temperature, **args)

    async def test_reports_match_expected_payloads_in_both_display_units(self):
        for unit in (False, True):
            self.device.fahrenheit = unit
            for variant, flags, suffix in (
                ("default", 0x23, bytes(5)),
                ("0x81", 0x81, bytes((0, 2)) + bytes(12) + bytes((3,))),
                ("0x21", 0x21, bytes(7)),
            ):
                with self.subTest(fahrenheit=unit, variant=variant):
                    self.events = [[0.02, state_frame(fahrenheit=unit)]]
                    rows = await self.burst(variant, state=None)
                    frame = self.writes.pop()
                    Response.construct(frame)  # Check frame checksum and CRC.
                    self.assertEqual(frame[9], FrameType.QUERY)
                    self.assertEqual(frame[10:-3], bytes(
                        (0x41, flags, 0, 0xFF, 1, 110)) + suffix)
                    self.assertEqual(rows[0]["status"], "reply")
                    self.assertEqual(rows[0]["temperature_byte"], 110)
        self.device.sound = True
        await self.burst("default", 26.5)
        self.assertEqual(self.writes[0][11], 0x63)
        self.assertEqual(self.writes[0][15], 103)

    async def test_enable_pair_first_report_silent(self):
        self.events = [[0.1, state_frame(FrameType.CONTROL)], [
            1.25, state_frame(active=True)]]
        rows = await self.burst(enable=True, paired=True)
        self.assertEqual([r["kind"] for r in rows], [
                         "enable", "report", "report"])
        self.assertEqual([r["status"] for r in rows], [
                         "reply", "timeout", "reply"])
        self.assertEqual([r["offset_ms"] for r in rows], [0, 700, 1860])
        self.assertEqual([r["elapsed_ms"] for r in rows], [100, 1160, 90])
        self.assertTrue(rows[-1]["follow_me"])
        self.assertEqual(rows[-1]["indoor_f"], 86)
        self.assertEqual(self.writes[1][10:-3], self.writes[2][10:-3])
        self.assertNotEqual(self.writes[1][-3], self.writes[2][-3])
        self.lan._disconnect.assert_not_called()
        self.lan.send.assert_not_called()

    async def test_control_state_preserved_and_released_once(self):
        self.events = [[0.1, state_frame(FrameType.CONTROL, active=True)]]
        rows = await self.burst(enable=True, enable_delay=0.55)
        self.assertEqual(rows[-1]["offset_ms"], 550)
        enable = self.writes[0]
        Response.construct(enable)
        self.assertEqual(enable[9], FrameType.CONTROL)
        # Existing target, raw fan, swing, turbo, eco, purifier, sleep and °F.
        self.assertEqual(enable[10:21], bytes((0x40, 3, 0x45, 67, 0x7F, 0x7F, 0,
                                              0x3C, 0xA0, 0xA0, 7)))
        self.assertEqual(enable[29], 48)
        self.assertEqual(self.device.target_temperature, 21)
        self.assertFalse(self.device.follow_me)
        await transport.release_follow_me(
            self.device, state=Response.construct(state_frame(active=True)))
        self.lan.send.assert_awaited_once()
        self.assertEqual(self.lan.send.await_args.kwargs, {"retries": 1})
        release = self.lan.send.await_args.args[0]
        expected = bytearray(enable[10:-3])
        expected[8] &= 0x7F
        self.assertEqual(release[10:-3], expected)

    async def test_both_silent_expected_spacing_and_one_disconnect(self):
        rows = await self.burst(paired=True, pair_delay=1.5)
        self.assertEqual([r["offset_ms"] for r in rows], [0, 1500])
        self.assertEqual([r["elapsed_ms"] for r in rows], [1500, 2000])
        self.assertEqual([r["status"] for r in rows], ["timeout", "timeout"])
        self.lan._disconnect.assert_called_once()

    async def test_clean_close_during_last_read_marks_lost_instead_of_timeout(self):
        async def read_then_close(*, timeout):
            if len(self.writes) == 1:
                return state_frame()
            self.protocol.alive = False
            self.clock += timeout
            raise TimeoutError

        self.lan._read = read_then_close
        rows = await self.burst(paired=True)
        self.assertEqual([r["status"] for r in rows],
                         ["reply", "connection lost"])
        self.assertEqual([r["offset_ms"] for r in rows], [0, 1160])
        self.assertEqual(rows[-1]["elapsed_ms"], 2000)
        self.lan._disconnect.assert_called_once()

    async def test_clean_close_during_first_read_stops_pair(self):
        async def close(*, timeout):
            self.protocol.alive = False
            self.clock += timeout
            raise TimeoutError

        self.lan._read = close
        rows = await self.burst(paired=True)
        self.assertEqual([r["status"] for r in rows], ["connection lost"])
        self.assertEqual(len(self.writes), 1)
        self.lan._disconnect.assert_called_once()

    async def test_ignore_stale_unsolicited_malformed_and_different_command_replies(self):
        self.queued = [state_frame(active=True)]
        damaged = bytearray(state_frame())
        damaged[-1] ^= 1
        self.events = [[0.05, frame] for frame in (
            state_frame(FrameType.REPORT), state_frame(FrameType.CONTROL),
            bytes(damaged), b"", GetStateCommand().tobytes())]
        rows = await self.burst()
        self.assertEqual(rows[0]["status"], "no valid reply")
        self.assertEqual(rows[0]["ignored"], 5)
        self.assertIsNone(rows[0]["follow_me"])
        self.assertFalse(self.queued)

    async def test_fresh_read_only(self):
        self.queued = [state_frame(active=True)]
        self.lan.send.return_value = [
            state_frame(), state_frame(FrameType.REPORT)]
        state = await transport.read_state(self.device)
        self.assertFalse(self.queued)
        self.assertFalse(state.follow_me)
        self.assertEqual(state.indoor_temperature, 20)
        self.assertEqual(self.lan.send.await_args.kwargs, {"retries": 1})
        self.lan.send.return_value = [state_frame(FrameType.REPORT)]
        self.assertIsNone(await transport.read_state(self.device))
        self.lan.send.side_effect = TimeoutError
        self.assertIsNone(await transport.read_state(self.device))

    async def test_status_disconnect_returns_no_sample_then_recovers(self):
        self.lan.send.side_effect = [
            ConnectionResetError(), transport.msmart_lan.ProtocolError(),
            [state_frame()]]
        self.assertIsNone(await transport.read_state(self.device))
        self.assertIsNone(await transport.read_state(self.device))
        self.assertIsNotNone(await transport.read_state(self.device))
        self.assertEqual(self.lan.send.await_count, 3)

    async def test_compressor_sample_excludes_stale_or_unavailable_data(self):
        data = bytearray(24)
        data[:6] = bytes((0xC1, 0, 0, 1, 77, 77))
        self.queued = [Command(FrameType.QUERY).tobytes(data)]
        self.lan.send.return_value = [state_frame()]
        self.assertIsNone(await transport.read_compressor(self.device))
        self.assertFalse(self.queued)
        for value in (0, 42, 255):
            data[4] = value
            self.lan.send.return_value = [
                Command(FrameType.QUERY).tobytes(data)]
            self.assertEqual(await transport.read_compressor(self.device),
                             None if value == 255 else value)
            self.assertEqual(self.lan.send.await_args.kwargs, {"retries": 1})

    async def test_stop_before_any_write_or_between_writes(self):
        self.assertEqual(await self.burst(should_stop=lambda: True), [])
        self.events = [[0.05, state_frame()]]
        rows = await self.burst(paired=True, should_stop=lambda: self.clock > 42.2)
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(self.writes), 1)

    async def test_abort_on_changed_target(self):
        self.events = [[0.05, state_frame(target=22)]]
        rows = await self.burst(paired=True)
        self.assertEqual(rows[0]["status"], "state changed")
        self.assertEqual(len(self.writes), 1)

    async def test_disconnect_propagates_cancellation_and_sanitizes_other_errors(self):
        self.events = [[0.1, asyncio.CancelledError()]]
        with self.assertRaises(asyncio.CancelledError):
            await self.burst(paired=True)
        self.lan._disconnect.assert_called_once()
        self.events = [[0.1, OSError("sensitive data")]]
        rows = await self.burst(paired=True)
        self.assertNotIn("sensitive data", json.dumps(rows))
        self.assertEqual(rows[0]["status"], "connection lost")
        self.assertEqual(len(rows), 1)

    async def test_never_write_on_expired_session(self):
        self.protocol.authenticated = False
        rows = await self.burst(enable=True)
        self.assertEqual(rows[0]["status"], "connection lost")
        self.assertIsNone(rows[0]["offset_ms"])
        self.assertFalse(self.writes)
        with self.assertRaises(ConnectionError):
            await transport.release_follow_me(
                self.device, state=Response.construct(state_frame(active=True)))
        self.lan.send.assert_not_called()

    async def test_invalid_release_never_sent(self):
        for state in (None, Response.construct(state_frame())):
            with self.subTest(state=state), self.assertRaises(ValueError):
                await transport.release_follow_me(self.device, state=state)
        self.lan.send.assert_not_called()

    async def test_invalid_parameters_rejected_before_enable(self):
        for kwargs in (dict(temperature=19.25), dict(temperature=float("nan")),
                       dict(variant="other"), dict(
                           pair_delay=-1), dict(state=None),
                       dict(state=Response.construct(state_frame(active=True)))):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                await self.burst(enable=True, **kwargs)
        self.assertFalse(self.writes)
