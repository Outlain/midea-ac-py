"""Short, serialized Follow Me bursts on the coordinator's existing session."""
from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from time import monotonic

from msmart import lan as msmart_lan
from msmart.const import FrameType
from msmart.device import AirConditioner
from msmart.device.AC.command import (Command, GetGroupDataCommand,
                                      GetStateCommand, Group1Response,
                                      Response, SetFollowMeTemperatureCommand,
                                      SetStateCommand, StateResponse)

from .standard_follow_me import encode_temperature, standard_frame, state_reply


def _report_frame(device: AirConditioner, variant: str, temperature: float) -> bytes:
    encoded = encode_temperature(temperature)
    if variant == "0x81":
        return standard_frame(temperature)
    if variant == "0x21":
        # Original development packet in mill1000/midea-msmart#298.
        body = bytes((0x41, 0x21, 0x00, 0xFF, 0x01, encoded)) + bytes(7)
        return Command(FrameType.QUERY).tobytes(body)
    if variant != "default":
        raise ValueError("Unknown Follow Me command")
    cmd = SetFollowMeTemperatureCommand()
    cmd.beep_on = bool(device.sound)
    cmd.temperature = temperature
    return cmd.tobytes()


def _control_frame(device: AirConditioner, state: StateResponse | None, enabled: bool) -> bytes:
    """Mirror msmart's apply() from a fresh reply, including raw fan and swing."""
    if (state is None or not state.power_on or state.error_code
            or state.operational_mode != AirConditioner.OperationalMode.COOL
            or state.follow_me is None or state.follow_me == enabled
            or state.target_temperature is None):
        raise ValueError(
            "Need a fresh Cool state with the opposite Follow Me setting")

    cmd = SetStateCommand()
    cmd.beep_on = bool(device.sound)
    cmd.power_on = state.power_on
    cmd.target_temperature = state.target_temperature
    cmd.operational_mode = state.operational_mode
    cmd.fan_speed = state.fan_speed
    cmd.swing_mode = state.swing_mode
    cmd.eco = state.eco
    cmd.turbo = state.turbo
    cmd.freeze_protection = bool(state.freeze_protection)
    cmd.sleep = state.sleep
    cmd.fahrenheit = state.fahrenheit
    cmd.purifier = state.purifier
    cmd.target_humidity = state.target_humidity if state.target_humidity is not None else 40
    cmd.aux_heat = state.aux_heat
    cmd.independent_aux_heat = state.independent_aux_heat
    cmd.follow_me = enabled
    return cmd.tobytes()


async def _drain(lan: msmart_lan.LAN) -> None:
    """Exclude queued frames from a previous poll or command."""
    if lan._alive:
        async for _ in lan._read_available():
            pass


def _connected(lan: msmart_lan.LAN) -> bool:
    """Only V3 protocols have an authenticated property."""
    return bool(lan._alive and getattr(lan._protocol, "authenticated", True))


async def read_state(device: AirConditioner) -> StateResponse | None:
    """One ordinary polling attempt, with no fallback to cached readings."""
    lan = device._lan
    try:
        await _drain(lan)
        replies = await lan.send(GetStateCommand().tobytes(), retries=1)
    except (msmart_lan.ProtocolError, OSError):
        return None
    for frame in reversed(replies):
        if state := state_reply(frame, FrameType.QUERY):
            return state
    return None


async def read_compressor(device: AirConditioner) -> int | None:
    """Read optional group 1 telemetry, excluding cached and queued samples."""
    lan = device._lan
    await _drain(lan)
    frames = await lan.send(GetGroupDataCommand(1).tobytes(), retries=1)
    for frame in reversed(frames):
        if (len(frame) >= 28 and frame[0] == 0xAA and frame[1] == len(frame) - 1
                and frame[9] == FrameType.QUERY):
            reply = Response.construct(frame)
            if isinstance(reply, Group1Response) and reply.compressor_frequency != 255:
                return reply.compressor_frequency
    return None


async def release_follow_me(device: AirConditioner, *, state: StateResponse) -> None:
    """Request release once. Caller checks the following poll independently."""
    if not _connected(device._lan):
        raise ConnectionError("AC session expired")
    await device._lan.send(_control_frame(device, state, False), retries=1)


async def _read_window(lan: msmart_lan.LAN, expected: FrameType,
                       deadline: float, row: dict) -> StateResponse | None:
    """Record only a matching valid AC state within this transmission window."""
    while (remaining := deadline - monotonic()) > 0:
        try:
            frame = await lan._read(timeout=remaining)
        except TimeoutError:
            break
        if state := state_reply(frame, expected):
            return state
        row["ignored"] += 1
    return None


async def run_burst(
    device: AirConditioner, variant: str, temperature: float, *,
    enable: bool, paired: bool, enable_delay: float, pair_delay: float,
    should_stop: Callable[[], bool], state: StateResponse | None = None,
) -> list[dict]:
    """Write once per step while the caller holds the device lock.

    In msmart-ng 2026.11.1, LAN.send() would wait two seconds and disconnect
    before the second write on a silent first report. Reuse the active session
    and its packet codec and reader with a deadline for each window instead.
    A reply in the second window could be a delayed reply to the first write.
    """
    if not all(math.isfinite(delay) and 0 < delay <= 5
               for delay in (enable_delay, pair_delay)):
        raise ValueError("Expected a positive delay up to five seconds")

    # Build every frame before sending anything. Each report has its own ID.
    frames = []
    if enable:
        frames.append(("enable", _control_frame(
            device, state, True), enable_delay))
    if paired:
        frames.append(("report", _report_frame(
            device, variant, temperature), pair_delay))
    frames.append(("report", _report_frame(device, variant, temperature), 2.0))

    lan = device._lan
    target = state.target_temperature if state else device.target_temperature
    rows = []
    started = None
    for index, (kind, frame, interval) in enumerate(frames):
        if should_stop():
            break
        row = {"kind": kind, "status": "connection lost", "elapsed_ms": None,
               "offset_ms": None, "indoor_f": None, "follow_me": None, "ignored": 0}
        if kind == "report":
            row.update(command=f"0x{frame[11]:02x}",
                       temperature_byte=frame[15])
        try:
            await _drain(lan)
            if should_stop():
                break
            rows.append(row)
            if not _connected(lan):
                break
            packet = msmart_lan._Packet.encode(device.id, frame)
            sent = monotonic()
            if started is None:
                started = sent
            lan._protocol.write(packet)
            row["offset_ms"] = round((sent - started) * 1000)
            deadline = sent + interval
            reply = await _read_window(lan, FrameType(frame[9]), deadline, row)
            row["elapsed_ms"] = round((monotonic() - sent) * 1000)
            if reply is not None:
                value = reply.indoor_temperature
                row.update(status="reply", follow_me=reply.follow_me,
                           indoor_f=None if value is None else round(32 + 1.8 * value, 1))
                if (not reply.power_on or reply.error_code
                        or reply.operational_mode != AirConditioner.OperationalMode.COOL
                        or reply.target_temperature != target):
                    row["status"] = "state changed"
                    break
            elif lan._protocol is None or not lan._protocol.alive:
                # A clean TCP close queues no error in msmart. Check the
                # transport before our own timeout cleanup closes it too.
                row["status"] = "connection lost"
                lan._disconnect()
                break
            else:
                row["status"] = "no valid reply" if row["ignored"] else "timeout"
            if index + 1 == len(frames) or should_stop():
                if reply is None:
                    lan._disconnect()
                break
            # Measure spacing from write to write even on a very fast reply.
            await asyncio.sleep(max(0, deadline - monotonic()))
        except asyncio.CancelledError:
            lan._disconnect()
            raise
        except (msmart_lan.ProtocolError, OSError, ValueError):
            if not rows or rows[-1] is not row:
                rows.append(row)
            lan._disconnect()
            break
    return rows
