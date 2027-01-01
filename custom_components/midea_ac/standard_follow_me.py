"""One-shot Follow Me test using Midea's full-length state query."""
from __future__ import annotations

import math
import struct

from msmart.const import FrameType
from msmart.device import AirConditioner
from msmart.device.AC.command import (Command, InvalidResponseException,
                                      Response, ResponseId, StateResponse)
from msmart.frame import InvalidFrameException


def encode_temperature(temperature: float) -> int:
    """Validate a rounded Celsius sample before building any probe frames."""
    if not (math.isfinite(temperature) and 10 <= temperature <= 35
            and temperature * 2 == int(temperature * 2)):
        raise ValueError("Expected a half-degree temperature from 10 to 35 °C")
    return int(temperature * 2) + 50


def standard_frame(temperature: float) -> bytes:
    """Build the full-length report using msmart framing and checksums."""
    # GetStateCommand with Follow Me option 0x01 and an external temperature.
    # https://github.com/mill1000/midea-msmart/pull/298#issuecomment-6930711233
    encoded = encode_temperature(temperature)
    body = bytes((0x41, 0x81, 0x00, 0xFF, 0x01, encoded, 0x00, 0x02))
    return Command(FrameType.QUERY).tobytes(body + bytes(12) + b"\x03")


def state_reply(reply: bytes, expected: FrameType) -> StateResponse | None:
    """Ignore unsolicited, malformed or unrelated messages on a shared LAN."""
    if (len(reply) < 11 or reply[0] != 0xAA or reply[1] != len(reply) - 1
            or reply[9] != expected or reply[10] != ResponseId.STATE):
        return None
    try:
        response = Response.construct(reply)
    except (InvalidFrameException, InvalidResponseException, ValueError,
            IndexError, struct.error):
        return None
    return response if isinstance(response, StateResponse) else None


async def send_standard_follow_me(
    device: AirConditioner, temperature: float
) -> StateResponse | None:
    """Send one half-degree Celsius reading. Caller holds the coordinator lock."""
    frame = standard_frame(temperature)

    # msmart-ng 2026.11.1 has no public variant selector. Reuse its authenticated
    # transport with one attempt. Leave cached climate state to the normal poll.
    frames = await device._lan.send(frame, retries=1)
    for reply in reversed(frames):
        if response := state_reply(reply, FrameType.QUERY):
            return response
    return None
