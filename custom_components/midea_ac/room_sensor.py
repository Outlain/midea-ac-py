"""Cool-mode Follow Me control, driven by the existing AC poll and its lock."""
from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from .standard_follow_me import send_standard_follow_me

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant, State
    from msmart.device import AirConditioner

_LOGGER = logging.getLogger(__name__)
CONF_ROOM = "room_temperature_sensor"
CONF_AUTO = "room_temperature_automatic"
CONF_STALE = "room_temperature_max_age"
CONF_SEEN = "room_temperature_last_seen"
DEFAULT_STALE = 30
INTERVAL = timedelta(minutes=3)
MIN_TEST_F = 50
MAX_TEST_F = 95


def _fahrenheit(value: float | None) -> float | None:
    return None if value is None else round(value * 1.8 + 32, 1)


def read_room(state: State | None, now: datetime, limit: timedelta,
              seen: State | None = None, *, require_seen: bool = False,
              since: datetime | None = None) -> tuple[float | None, str]:
    """Check freshness independently of changes in the temperature value."""
    if state is None or state.state in ("unknown", "unavailable"):
        return None, "Sensor unavailable"
    if state.attributes.get("restored"):
        return None, "Waiting for a fresh reading"
    if not timedelta(0) <= now - state.last_reported < limit:
        return None, "Stale temperature"
    if since and state.last_reported < since:
        return None, "Waiting for a fresh reading"
    if require_seen:
        if seen is None or seen.attributes.get("restored"):
            return None, "Last seen unavailable"
        try:
            stamp = datetime.fromisoformat(seen.state)
            if not timedelta(0) <= now - stamp < limit:
                return None, "Stale last seen"
            if since and stamp < since:
                return None, "Waiting for a fresh last seen"
        except (ValueError, TypeError, OverflowError):
            return None, "Invalid last seen"
    try:
        temp = float(state.state)
    except (ValueError, TypeError, OverflowError):
        return None, "Invalid temperature"
    unit = state.attributes.get("unit_of_measurement")
    if unit == "°F":
        temp = (temp - 32) * 5 / 9
    elif unit != "°C":
        return None, "Unsupported temperature unit"
    if not math.isfinite(temp) or not 10 <= temp <= 35:
        return None, "Temperature outside 10–35 °C"
    return round(temp * 2) / 2, "Ready for test"


class RoomSensor:
    """One external source per AC. Only the coordinator performs device I/O."""

    def __init__(self, hass: HomeAssistant, device: AirConditioner, options,
                 started: datetime) -> None:
        self._get = hass.states.get
        self._device = device
        self.entity_id = options[CONF_ROOM]
        self.seen_id = options.get(CONF_SEEN)
        self.automatic = bool(options.get(CONF_AUTO, False))
        self._limit = timedelta(minutes=options.get(CONF_STALE, DEFAULT_STALE))
        self._started = started
        self._next_send = started
        self._owns_follow_me = False
        self._was_active = False
        self._last_attempt: datetime | None = None
        self._last_value: float | None = None
        self._last_result: str | None = None
        self._release_result: str | None = None
        self._test_details: dict = {}
        self._awaiting_poll = False
        self._test_temperature_f = 80.0
        self.use_test_temperature = False
        self.status = "Waiting for a fresh reading"

    @property
    def test_temperature_f(self) -> float:
        """Local input for the next armed manual test, never an AC target."""
        return self._test_temperature_f

    @test_temperature_f.setter
    def test_temperature_f(self, value: float) -> None:
        if not math.isfinite(value) or not MIN_TEST_F <= value <= MAX_TEST_F:
            raise ValueError("Test temperature must be 50–95 °F")
        self._test_temperature_f = value

    @property
    def attributes(self) -> dict:
        return {
            "temperature_source": self.entity_id,
            "automatic": self.automatic,
            "max_age_minutes": self._limit.total_seconds() / 60,
            "last_seen_source": self.seen_id,
            "last_attempt_utc": self._last_attempt.isoformat() if self._last_attempt else None,
            "last_attempt_celsius": self._last_value,
            "last_attempt_fahrenheit": _fahrenheit(self._last_value),
            "last_result": self._last_result,
            "follow_me_reported": self._device.follow_me,
            "fallback": self._release_result,
            **self._test_details,
        }

    @property
    def _cooling(self) -> bool:
        ac = self._device
        return bool(ac.online and ac.power_state and
                    ac.operational_mode == ac.OperationalMode.COOL)

    @property
    def owns_follow_me(self) -> bool:
        return self._owns_follow_me

    async def release(self) -> None:
        """Best effort once on a fresh AC poll. Never take over an existing remote."""
        ac = self._device
        if not self._owns_follow_me:
            return
        self._owns_follow_me = False
        self._was_active = False
        self._last_result = None
        self._release_result = "Waiting for AC timeout"
        if not self._cooling or not ac.follow_me:
            if ac.online and ac.follow_me is False:
                self._release_result = "AC reports Follow Me off"
            return
        # msmart uses a full-state write. The coordinator refreshed the physical
        # AC under lock. Do not flush unrelated staged changes in the proxy.
        ac.follow_me = False
        try:
            await ac.apply()
            self._release_result = "Requested Follow Me off"
        except Exception as err:
            # Do not let optional sensor failures break ordinary AC control.
            _LOGGER.warning("Follow Me release failed (%s)",
                            type(err).__name__)

    async def update(self, now: datetime, *, test: bool = False,
                     standard: bool = False) -> bool:
        """Evaluate after a device refresh. True only for a sent request."""
        ac = self._device
        if (test and self.automatic) or (standard and not test):
            return False
        if self._awaiting_poll and not test and ac.online:
            self._test_details.update(
                indoor_next_poll_f=_fahrenheit(ac.indoor_temperature),
                follow_me_next_poll=ac.follow_me,
                next_poll_utc=now.isoformat(),
            )
            self._awaiting_poll = False
        if not self._cooling:
            self.status = "Waiting for Cool mode" if ac.online else "AC offline"
            if ac.online:
                # No state writes outside Cool. Let the firmware expire the report.
                self._owns_follow_me = False
                self._was_active = False
                self._last_result = None
            return False

        requested = self.test_temperature_f if test and self.use_test_temperature else None
        if requested is not None:
            # Consume the override before I/O, even if the query times out.
            self.use_test_temperature = False
            value = round((requested - 32) * 10 / 9) / 2
        else:
            value, reason = read_room(
                self._get(self.entity_id), now, self._limit,
                self._get(self.seen_id) if self.seen_id else None,
                require_seen=bool(self.seen_id),
                since=self._started if self.automatic else None,
            )
            if value is None:
                self.status = reason
                await self.release()
                return False

        if self._was_active and ac.follow_me is False:
            self._was_active = False
            self._owns_follow_me = False
            self._last_result = "AC reports Follow Me off"

        if not self.automatic and not test:
            self.status = self._last_result or reason
            return False
        if not test and now < self._next_send:
            self.status = self._last_result or "Waiting for next report"
            return False

        self._next_send = now + INTERVAL
        self._last_attempt = now
        self._last_value = value
        self._release_result = None
        previously_active = bool(ac.follow_me)
        if test:
            self._test_details = {
                "last_command": "Standard (0x81)" if standard else "Default",
                "last_attempt_source": "Test temperature" if requested is not None else self.entity_id,
                "requested_test_f": requested,
                "indoor_before_f": _fahrenheit(ac.indoor_temperature),
                "follow_me_before": ac.follow_me,
                "indoor_reply_f": None,
                "follow_me_reply": None,
                "indoor_next_poll_f": None,
                "follow_me_next_poll": None,
                "next_poll_utc": None,
            }
            self._awaiting_poll = True

        try:
            if standard:
                reply = await send_standard_follow_me(ac, value)
                if reply is None:
                    self.status = self._last_result = "No valid state reply"
                    return False
            else:
                # The pinned library updates the device in place and can return
                # normally without a reply. Check availability before reading it.
                await ac.send_follow_me_temperature(value)
                if not ac.online:
                    self.status = self._last_result = "No AC response"
                    return False
                reply = ac
        except TimeoutError:
            self.status = self._last_result = "No AC response" if standard else "Send failed"
            return False
        except Exception as err:
            _LOGGER.warning("Room report failed (%s)", type(err).__name__)
            self.status = self._last_result = "Send failed"
            return False
        if test:
            self._test_details.update(
                indoor_reply_f=_fahrenheit(reply.indoor_temperature),
                follow_me_reply=reply.follow_me,
            )
        self._was_active = bool(reply.follow_me)
        if self._was_active and not previously_active:
            self._owns_follow_me = True
        self.status = self._last_result = (
            "Follow Me reported on" if self._was_active else "Sent, Follow Me unconfirmed"
        )
        return True
