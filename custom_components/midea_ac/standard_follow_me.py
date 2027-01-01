"""One-shot Follow Me test using Midea's full-length state query."""
from __future__ import annotations

import math
import struct

from msmart.const import FrameType
from msmart.device import AirConditioner
from msmart.device.AC.command import (Command, InvalidResponseException,
                                      Response, ResponseId, StateResponse)
from msmart.frame import InvalidFrameException


async def send_standard_follow_me(
    device: AirConditioner, temperature: float
) -> StateResponse | None:
    """Send one half-degree Celsius reading. Caller holds the coordinator lock."""
    if not (math.isfinite(temperature) and 10 <= temperature <= 35
            and temperature * 2 == int(temperature * 2)):
        raise ValueError("Expected a half-degree temperature from 10 to 35 °C")

    # GetStateCommand with Follow Me option 0x01 and an external temperature.
    # https://github.com/mill1000/midea-msmart/pull/298#issuecomment-6930711233
    encoded = int(temperature * 2) + 50
    body = bytes((0x41, 0x81, 0x00, 0xFF, 0x01, encoded, 0x00, 0x02))
    frame = Command(FrameType.QUERY).tobytes(body + bytes(12) + b"\x03")

    # msmart-ng 2026.11.1 has no public variant selector. Reuse its authenticated
    # transport with one attempt. Leave cached climate state to the normal poll.
    frames = await device._lan.send(frame, retries=1)
    for reply in reversed(frames):
        # Unsolicited reports and other command types are not query replies.
        if (len(reply) < 11 or reply[0] != 0xAA or reply[1] != len(reply) - 1
                or reply[9] != FrameType.QUERY or reply[10] != ResponseId.STATE):
            continue
        try:
            response = Response.construct(reply)
        except (InvalidFrameException, InvalidResponseException, ValueError,
                IndexError, struct.error):
            continue
        if isinstance(response, StateResponse):
            return response
    return None
