"""Finite, user-started Follow Me experiments. No thermostat emulation."""
from __future__ import annotations

import asyncio
import logging
from collections import Counter, deque
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import UTC, datetime
from time import monotonic

from .const import DOMAIN
from .probe_notify import notify_success
from .probe_transport import (read_compressor, read_state, release_follow_me,
                              run_burst)
from .room_sensor import MAX_TEST_F, MIN_TEST_F, _fahrenheit

_LOGGER = logging.getLogger(__name__)

# Start with the sequence observed on a wired controller. A gap tests whether
# the normal query immediately before a report affects the AC's response.
_CASES = {
    f"{label} / {lead} / {'pair' if paired else 'single'}": (variant, lead, paired)
    for label, variant in (("0x81", "0x81"), ("Default", "default"), ("0x21", "0x21"))
    for paired in (True, False)
    for lead in ("enable", "direct", "quiet")
}
SCENARIOS = tuple(_CASES)
SAMPLES = (15, 30, 60, 180, 300, 600)
MAX_RETRIES = 2
# One test plus one confirmation and up to two interrupted retries per label.
HISTORY_LIMIT = len(SCENARIOS) * (2 + MAX_RETRIES)
RECOVERY_SECONDS = 90


def probe_store(hass, entry_id):
    """Keep independent, bounded results for each configuration entry."""
    from homeassistant.helpers.storage import Store
    return Store(hass, 1, f"{DOMAIN}.follow_me.{entry_id}", private=True, atomic_writes=True)


def _now() -> str:
    return datetime.now(UTC).isoformat()


class _Halt(Exception):
    """A user action or a safety check ended the run."""


def _match(case: dict, sample: dict) -> bool:
    before, after = case["before"]["indoor_f"], sample.get("indoor_f")
    target = case["encoded_f"]
    return (before is not None and after is not None
            and abs(before - target) >= 3 and abs(after - target) <= 1)


def _below_target(sample: dict) -> bool:
    return (sample["indoor_f"] is not None and sample["target_f"] is not None
            and sample["indoor_f"] <= sample["target_f"] - 2)


def _classify(case: dict) -> str:
    """Require measured cooling under conditions that contradict normal control."""
    if case.get("incomplete"):
        return "Incomplete"
    before = case["before"]
    polls = [p for p in case["polls"] if p["valid"]]
    # A model can report its intake sensor throughout Follow Me. In that
    # case require the flag and an intake still below the fixed setpoint.
    correlated = [p for p in polls if _match(case, p)
                  or (p["follow_me"] is True and _below_target(p))]
    cooling = [p for p in correlated if (p["compressor_hz"] or 0) > 0]
    if (_below_target(before) and before["compressor_hz"] == 0
            and case["encoded_f"] >= before["target_f"] + 2 and len(cooling) >= 2):
        return "Candidate"
    if any(_match(case, p) or p["follow_me"] is True for p in polls):
        return "Accepted"
    if any(r["kind"] == "report" and r["status"] == "reply" for r in case["frames"]):
        return "Acknowledged"
    return "Unconfirmed"


def _evidence(case: dict) -> str:
    """Describe observations separately from command delivery and causality."""
    polls = [p for p in case["polls"] if p.get("valid")]
    reports = [r for r in case["frames"] if r["kind"]
               == "report" and r["offset_ms"] is not None]
    if not reports:
        return "No temperature report sent, incomplete burst"
    matches = sum(_match(case, p) for p in polls)
    flags = any(p.get("follow_me") for p in polls)
    idle = case["before"]["compressor_hz"] == 0
    started = idle and any((p.get("compressor_hz") or 0) > 0 for p in polls)
    evidence = []
    if matches:
        evidence.append(f"{matches} matching poll(s)")
    if flags:
        evidence.append("flag on")
    if started:
        evidence.append("compressor started")
    if case.get("incomplete"):
        evidence.append("incomplete burst")
    if any("recovered_s" in gap for gap in case.get("gaps", [])):
        evidence.append("reconnected")
    if not polls:
        evidence.append("no valid poll")
    elif not (matches or flags or started):
        evidence.append("no observed change")
    if case["before"]["compressor_hz"] is None or not any(
            p.get("compressor_hz") is not None for p in polls):
        evidence.append("compressor data unavailable")
    replies = sum(r["status"] == "reply" for r in reports)
    return f"{replies}/{len(reports)} replies, " + ", ".join(evidence)


class FollowMeProbe:
    """Record one selected scenario or one complete pass, never resume on boot."""

    def __init__(self, coordinator, device, options=None) -> None:
        self._coordinator = coordinator
        self._ac = device
        self._options = options or {}
        self._entry_id = ""
        self.selection = SCENARIOS[0]
        self.pair_delay = 1.16
        self.enable_delay = 0.70
        self.status = "Ready"
        self.history: list[dict] = []
        self._store = None
        self._storage_error = False
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._reason = ""
        self._intervened = False
        self._target = None
        self._group1_misses = 0
        self._group1_supported = False
        self._run_id = None
        self._may_be_active = False
        self._unreachable = False

    async def async_load(self, entry_id: str) -> None:
        self._entry_id = entry_id
        self._store = probe_store(self._coordinator.hass, entry_id)
        try:
            saved = await self._store.async_load()
            if saved and saved.get("history"):
                self.history = saved["history"][-HISTORY_LIMIT:]
                self._run_id = self.history[-1]["run"]
                self.status = saved.get("status", "Ready")
                if saved.get("running") and self.history[-1].get("level") != "Verified":
                    self.status = "Interrupted on restart"
                    if self.history[-1]["result"] == "Running":
                        self.history[-1]["result"] = self.status
                    await self._save()
        except Exception as err:
            self._storage_error = True
            self._store = None
            _LOGGER.warning("Test history unavailable (%s)",
                            type(err).__name__)

    async def _save(self) -> None:
        if self._store is None:
            return
        try:
            await self._store.async_save({
                "history": deepcopy(self.history),
                "running": self.running, "status": self.status,
            })
            self._storage_error = False
        except Exception as err:
            self._storage_error = True
            _LOGGER.warning("Could not save test history (%s)",
                            type(err).__name__)

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def attributes(self) -> dict:
        """Keep recorder attributes small and immutable between updates."""
        rows = [row for row in self.history if row["run"] == self._run_id]
        # The latest attempt supersedes a retryable interruption. Never count
        # verification as an additional combination or lose the full archive.
        by_case = {row["case"]: row for row in rows}
        latest = rows[-1] if rows else {}
        verified = latest.get("level") == "Verified"
        return {
            "running": self.running,
            "history_save_error": self._storage_error,
            "completed": sum(row.get("complete", False) for row in by_case.values()),
            "incomplete_bursts": [name for name, row in by_case.items() if row.get("incomplete")],
            "retries": sum(row.get("attempt", 1) > 1 for row in rows),
            "verified": verified,
            "winning_combination": latest["case"] if verified else None,
            "notifications": dict(latest.get("notifications", {})),
            "total": latest.get("total", 0),
            "latest": deepcopy(latest) or None,
            "results": [f"{r['case']} — {r['result']}" for r in by_case.values()],
        }

    def _publish(self, status: str) -> None:
        self.status = status
        self._coordinator.async_update_listeners()

    def start(self, all_tests: bool) -> bool:
        """Start in the background, keeping the button action short."""
        if self.running:
            return False
        room = self._coordinator.room
        if (not room or room.automatic or room.owns_follow_me
                or self._coordinator.device.has_pending_changes
                or not self._cooling() or self._ac.follow_me is not False):
            self._publish(
                "Need idle controls, Cool, Follow Me and automatic reports off")
            return False
        requested = room.test_temperature_f
        if (self.selection not in _CASES or not MIN_TEST_F <= requested <= MAX_TEST_F
                or not 0.45 <= self.enable_delay <= 3 or not 0.5 <= self.pair_delay <= 3):
            self._publish("Check test settings")
            return False
        self._stop.clear()
        self._intervened = False
        self._unreachable = False
        self._target = self._ac.target_temperature
        self._run_id = _now()
        room.use_test_temperature = False
        cases = SCENARIOS if all_tests else (self.selection,)
        self._task = self._coordinator.hass.async_create_background_task(
            self._run(cases, requested), f"{DOMAIN} Follow Me test", eager_start=False)
        self._publish("Starting")
        return True

    def interrupt(self, reason: str = "AC controls changed") -> None:
        """Prioritize user control, including any Follow Me change."""
        if self.running:
            self._intervened = True
            self._reason = reason
            self._stop.set()

    async def stop(self) -> None:
        """Wake any delay immediately and let the current LAN read finish."""
        if self.running:
            if not self._stop.is_set():
                self._reason = "Stopped by user"
                self._stop.set()
            await asyncio.shield(self._task)

    def _cooling(self) -> bool:
        ac = self._ac
        return bool(ac.online and ac.power_state and
                    ac.operational_mode == ac.OperationalMode.COOL)

    def _changed(self) -> bool:
        room = self._coordinator.room
        return (not room or room.automatic or self._coordinator.device.has_pending_changes
                or (self._ac.online and (not self._cooling()
                    or self._ac.target_temperature != self._target)))

    def check_poll(self) -> None:
        if self.running and self._changed():
            self.interrupt()
        elif self.running and not self._ac.online and not self._stop.is_set():
            self._publish("AC unavailable — waiting for a fresh reading")

    def _check(self) -> None:
        self.check_poll()
        if self._stop.is_set():
            raise _Halt(self._reason)

    async def _wait_until(self, deadline: float) -> None:
        self._check()
        try:
            async with asyncio.timeout(max(0, deadline - monotonic())):
                await self._stop.wait()
        except TimeoutError:
            pass
        self._check()

    async def _compressor(self) -> int | None:
        """Keep polling supported telemetry. Recheck unknown support next trial."""
        if not self._group1_supported and self._group1_misses >= 2:
            return None
        try:
            hz = await read_compressor(self._ac)
            if hz is not None:
                self._group1_supported = True
                self._group1_misses = 0
                return hz
        except Exception as err:
            _LOGGER.debug("Optional Group 1 unavailable (%s)",
                          type(err).__name__)
        self._group1_misses += 1
        return None

    def _validate(self, state) -> None:
        if (not state.power_on or state.operational_mode != self._ac.OperationalMode.COOL
                or state.target_temperature is None or state.target_temperature != self._target
                or state.error_code):
            self._intervened = True
            raise _Halt("Mode, target, power or error state changed")

    @asynccontextmanager
    async def _fresh(self, case: dict, phase: str, *, cleanup: bool = False):
        """Retry only status reads. Hold the lock through any dependent write."""
        begin = monotonic()
        gap = None
        # An explicit stop permits one immediate cleanup read, never a retry.
        for attempt in range(10):
            if attempt:
                remaining = RECOVERY_SECONDS - (monotonic() - begin)
                if remaining <= 0:
                    break
                await self._wait_until(monotonic() + min(remaining, 3 * attempt, 15))
            async with self._coordinator._lock:
                if cleanup and (self._intervened or self._changed()):
                    raise _Halt("AC controls changed")
                if not cleanup or attempt:
                    self._check()
                state = await read_state(self._ac)
                if self._intervened or self._changed():
                    raise _Halt(self._reason or "AC controls changed")
                if not cleanup or attempt:
                    self._check()
                if state is not None:
                    self._validate(state)
                    if gap is not None:
                        gap["recovered_s"] = round(monotonic() - begin, 2)
                    yield state
                    return
            if self._stop.is_set():
                raise _Halt(self._reason)
            if gap is None:
                gap = {"phase": phase, "utc": _now(), "failed_reads": 0}
                case.setdefault("gaps", []).append(gap)
            gap["failed_reads"] += 1
            self._publish(
                f"{case['index']}/{case['total']} — reconnecting during {phase}")
        self._unreachable = True
        raise _Halt("Stopped — AC did not reconnect")

    @staticmethod
    def _snapshot(state, hz) -> dict:
        return {
            "valid": True,
            "indoor_f": _fahrenheit(state.indoor_temperature),
            "target_f": _fahrenheit(state.target_temperature),
            "display": "°F" if state.fahrenheit else "°C",
            "follow_me": state.follow_me, "compressor_hz": hz,
        }

    @asynccontextmanager
    async def _baseline(self, case: dict):
        """Do not combine a pre-outage compressor sample with a fresh state."""
        self._group1_misses = 0
        for attempt in range(2):
            if attempt:
                await self._wait_until(monotonic() + 3)
            async with self._coordinator._lock:
                self._check()
                hz = await self._compressor()
            gaps = len(case.get("gaps", []))
            async with self._fresh(case, "baseline") as state:
                if state.follow_me is not False:
                    raise _Halt("Follow Me already active or unknown")
                if len(case.get("gaps", [])) > gaps:
                    hz = None
                if hz is None and not attempt:
                    continue
                case["before"] = self._snapshot(state, hz)
                # Keep the status query last and the lock held until the burst.
                yield state
                return

    async def _begin(self, case: dict) -> float:
        variant, lead, paired = _CASES[case["case"]]
        async with self._baseline(case) as state:
            before = case["before"]
            if case["phase"] == "verify" and (
                before["compressor_hz"] != 0 or not _below_target(before)
            ):
                # No trial has been sent. Leave the confirmation eligible for
                # a delayed retry if the baseline was lost in transit.
                if before["compressor_hz"] is None:
                    case.update(incomplete=True, writes=0)
                    return monotonic()
                raise _Halt("AC no longer idle below target for verification")
            if lead == "quiet":
                # Reserve a quiet gap so regular polling cannot insert a query.
                await self._wait_until(monotonic() + 4)
            self._check()
            case["sent_utc"] = _now()
            case["frames"] = await run_burst(
                self._ac, variant, case["encoded_c"], state=state,
                enable=lead == "enable", paired=paired,
                enable_delay=case["enable_delay_s"], pair_delay=case["pair_delay_s"],
                should_stop=lambda: self._stop.is_set() or self._changed())
            end = monotonic()
            rows = case["frames"]
            case["writes"] = sum(r["offset_ms"] is not None for r in rows)
            self._may_be_active = case["writes"] > 0
            self._check()
            if not rows or any(r["status"] == "state changed" for r in rows):
                self._intervened = True
                raise _Halt("Incomplete transmission or changed AC state")
            # A dropped connection may have delivered the last write. Observe
            # and clean up before scheduling any retry as a separate trial.
            if (len(rows) != 1 + int(paired) + int(lead == "enable")
                    or any(r["status"] == "connection lost" for r in rows)):
                case["incomplete"] = True
                return end
            # Measure observations relative to the last write, not its timeout.
            return end - rows[-1]["elapsed_ms"] / 1000

    async def _observe(self, case: dict, origin: float, seconds: int) -> None:
        if case["polls"] and case["polls"][-1]["elapsed_s"] >= seconds - 3:
            # A slow recovery must not manufacture several identical samples.
            case.setdefault("missed_samples_s", []).append(seconds)
            return
        await self._wait_until(origin + seconds)
        async with self._fresh(case, f"{seconds}s poll") as state:
            sample = {"scheduled_s": seconds, "elapsed_s": round(monotonic() - origin, 2),
                      "utc": _now(), "valid": False}
            case["polls"].append(sample)
            sample.update(self._snapshot(state, await self._compressor()))
            self._check()

    async def _finish(self, case: dict) -> None:
        """Only clear a new flag with a verified baseline and unchanged controls."""
        if not self._may_be_active:
            return
        self._may_be_active = False
        case["cleanup"] = "Unverified, wait for firmware timeout"
        if self._intervened or self._changed() or self._unreachable:
            return
        try:
            async with self._fresh(case, "cleanup", cleanup=True) as state:
                if state.follow_me is True:
                    case["release_requested"] = True
                    try:
                        await release_follow_me(self._ac, state=state)
                    except Exception as err:
                        case["release_error"] = type(err).__name__
            if case.get("release_requested"):
                async with self._fresh(case, "release check", cleanup=True) as verified:
                    state = verified
            if state.follow_me is False:
                case["cleanup"] = "AC reports Follow Me off"
                case["off_indoor_f"] = _fahrenheit(state.indoor_temperature)
        except Exception as err:
            _LOGGER.debug("Follow Me release unverified (%s)",
                          type(err).__name__)

    async def _confirm_idle(self, case: dict, prefix: str) -> None:
        """Check return to internal sensing and idle twice, up to five minutes."""
        self._publish(f"{prefix} — checking return to idle")
        snapshots = case["after_release"] = []
        consecutive = 0
        for _ in range(10):
            await self._wait_until(monotonic() + 30)
            async with self._fresh(case, "return to idle") as state:
                if state.follow_me is not False:
                    raise _Halt("Follow Me active again after release")
                sample = self._snapshot(state, await self._compressor())
                self._check()
            snapshots.append(dict(sample, utc=_now()))
            if _below_target(sample) and sample["compressor_hz"] == 0:
                consecutive += 1
                if consecutive == 2:
                    return
            else:
                consecutive = 0
        raise _Halt("Could not verify return to idle below target")

    async def _case(self, case: dict) -> None:
        prefix = f"{case['index']}/{case['total']} {case['case']}"
        if case["phase"] == "verify":
            prefix += " verification"
        if case["attempt"] > 1:
            prefix += f" retry {case['attempt'] - 1}"
        self._publish(f"{prefix} — checking AC")
        await self._save()
        origin = await self._begin(case)
        self._publish(f"{prefix} — observing")
        await self._save()
        for seconds in SAMPLES:
            await self._observe(case, origin, seconds)
            case["evidence"] = _evidence(case)
            self._publish(f"{prefix} — {seconds}s, {case['evidence']}")
            await self._save()
        await self._finish(case)
        self._check()
        if case["writes"] and "off_indoor_f" not in case:
            raise _Halt("Follow Me release unverified")
        case["level"] = _classify(case)
        if case["level"] == "Candidate":
            await self._confirm_idle(case, prefix)
            if case["phase"] == "verify":
                case["level"] = "Verified"
        elif _match(case, {"indoor_f": case.get("off_indoor_f")}):
            raise _Halt("AC still reports the test temperature")
        case["complete"] = not case.get("incomplete", False)
        case["result"] = f"{case['level']} — {_evidence(case)}"
        if case["phase"] == "verify" and case["level"] != "Verified":
            case["result"] = "Repeat inconclusive — " + case["result"]

    async def _run(self, cases: tuple, requested: float) -> None:
        encoded = round((requested - 32) * 10 / 9) / 2
        status = "Interrupted"
        queue = deque((i, name, "test", 1) for i, name in enumerate(cases, 1))
        retries = Counter()
        try:
            while queue:
                self._check()
                index, label, phase, attempt = queue.popleft()
                case = {"case": label, "run": self._run_id, "index": index, "total": len(cases),
                        "phase": phase, "attempt": attempt,
                        "started_utc": _now(), "requested_f": requested,
                        "encoded_c": encoded, "encoded_f": _fahrenheit(encoded),
                        "enable_delay_s": self.enable_delay, "pair_delay_s": self.pair_delay,
                        "frames": [], "polls": [], "result": "Running"}
                self.history.append(case)
                del self.history[:-HISTORY_LIMIT]
                await self._case(case)
                self._check()
                if case["level"] == "Incomplete":
                    if retries[label] < MAX_RETRIES:
                        retries[label] += 1
                        queue.append((index, label, phase, attempt + 1))
                        case["result"] += " (retry queued)"
                    else:
                        case["result"] += " (retry limit)"
                elif case["level"] == "Candidate":
                    queue.appendleft((index, label, "verify", 1))
                elif case["level"] == "Verified":
                    status = f"Verified — {label}"
                    # A restart must never repeat a trial or resend an alert.
                    self._publish(status)
                    await self._save()
                    case["notifications"] = await notify_success(
                        self._coordinator.hass, self._entry_id, self._options, case)
                    break
            else:
                missed = len(self.attributes["incomplete_bursts"])
                status = (f"Finished — {missed} incomplete, no verified result" if missed
                          else f"Completed {len(cases)}/{len(cases)} — no verified result")
        except _Halt as err:
            status = str(err)
        except Exception as err:
            status = f"Stopped ({type(err).__name__})"
            _LOGGER.warning("Follow Me test %s", status)
        finally:
            if self.history and self.history[-1]["run"] == self._run_id:
                last = self.history[-1]
                await self._finish(last)
                if last["result"] == "Running":
                    last["result"] = status
            self._task = None
            self._publish(status)
            await self._save()
            self._coordinator.async_update_listeners()
