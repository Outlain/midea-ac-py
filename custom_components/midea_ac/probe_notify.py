"""One local success notice and an optional Companion App alert."""
from __future__ import annotations

import asyncio
import logging
import re

CONF_SUCCESS_NOTIFY = "follow_me_success_notification"

_LOGGER = logging.getLogger(__name__)


def mobile_services(hass) -> list[str]:
    """Offer individual registered Companion App actions, never a broadcast."""
    return sorted(
        f"notify.{service}"
        for service in hass.services.async_services_for_domain("notify")
        if re.fullmatch(r"mobile_app_[a-z0-9_]+", service)
    )


async def notify_success(hass, entry_id: str, options: dict, case: dict) -> dict:
    """Report a verified result once, without putting a phone name in history."""
    title = "Midea Follow Me test succeeded"
    message = (
        f"Cooling repeated with {case['case']} at {case['encoded_f']:g} °F. "
        "Testing stopped. Check that your AC has returned to its internal sensor. "
        "Automatic room reports remain off."
    )
    outcome = {"home_assistant": "failed", "mobile": "disabled"}
    try:
        from homeassistant.components.persistent_notification import \
            async_create

        async_create(hass, message, title=title,
                     notification_id=f"midea_ac_follow_me_{entry_id}")
        outcome["home_assistant"] = "created"
    except Exception as err:
        _LOGGER.warning("Could not create Follow Me notification (%s)",
                        type(err).__name__)

    target = options.get(CONF_SUCCESS_NOTIFY)
    if not target:
        return outcome
    try:
        # The selected phone may have been removed during the run.
        if target not in mobile_services(hass):
            outcome["mobile"] = "unavailable"
            return outcome
        async with asyncio.timeout(10):
            await hass.services.async_call(
                "notify", target.removeprefix("notify."),
                {"title": title, "message": message}, blocking=True,
            )
        outcome["mobile"] = "requested"
    except Exception as err:
        outcome["mobile"] = "failed"
        _LOGGER.warning("Could not request Follow Me phone alert (%s)",
                        type(err).__name__)
    return outcome
