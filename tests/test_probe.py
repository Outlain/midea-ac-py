"""Exercise a whole run with accelerated time, including interrupted LAN sessions."""
import asyncio
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from msmart.device import AirConditioner as AC

from custom_components.midea_ac import probe


def state(**changes):
    return SimpleNamespace(**dict(
        dict(power_on=True, operational_mode=AC.OperationalMode.COOL, error_code=0,
             indoor_temperature=20, target_temperature=23, follow_me=False,
             fahrenheit=True), **changes))


class TestProbe(IsolatedAsyncioTestCase):
    def setUp(self):
        self.clock = 100.
        self.ac = AC("192.0.2.1", 123, 6444)
        self.ac._online = True
        self.ac.power_state = True
        self.ac.operational_mode = AC.OperationalMode.COOL
        self.ac.target_temperature = 23
        self.ac.follow_me = False
        self.room = SimpleNamespace(automatic=False, owns_follow_me=False,
                                    test_temperature_f=86, use_test_temperature=True)
        self.coord = SimpleNamespace(
            room=self.room, _lock=asyncio.Lock(), async_update_listeners=Mock(),
            device=SimpleNamespace(has_pending_changes=False),
            hass=SimpleNamespace(async_create_background_task=self.new_task))
        self.probe = probe.FollowMeProbe(self.coord, self.ac)
        self.probe._wait_until = self.advance
        self.enterContext(patch.object(probe, "monotonic", lambda: self.clock))
        self.read = self.enterContext(patch.object(
            probe, "read_state", return_value=state()))
        self.hz = self.enterContext(patch.object(
            probe, "read_compressor", return_value=0))
        self.burst = self.enterContext(patch.object(
            probe, "run_burst", side_effect=self.transmit))
        self.release = self.enterContext(
            patch.object(probe, "release_follow_me"))
        self.notify = self.enterContext(patch.object(
            probe, "notify_success", return_value={"home_assistant": "created", "mobile": "disabled"}))

    def new_task(self, coro, name, *, eager_start):
        self.assertFalse(eager_start)
        return asyncio.create_task(coro, name=name)

    async def transmit(self, device, variant, temperature, *, enable, paired, **kwargs):
        self.assertTrue(self.coord._lock.locked())
        self.assertIs(device, self.ac)
        self.assertFalse(kwargs["should_stop"]())
        self.assertFalse(kwargs["state"].follow_me)
        kinds = ["enable"] * enable + ["report"] * (1 + paired)
        return [dict(kind=kind, status="timeout", offset_ms=i*1000, elapsed_ms=0)
                for i, kind in enumerate(kinds)]

    async def advance(self, deadline):
        self.clock = max(self.clock, deadline)
        await asyncio.sleep(0)
        self.probe._check()

    async def run_cases(self, full=False):
        self.assertTrue(self.probe.start(full))
        self.assertFalse(self.probe.start(full))
        await self.probe._task
        self.assertFalse(self.probe.running)
        return self.probe.history[-1]

    async def test_one_pass(self):
        await self.run_cases(True)
        self.assertEqual(len(probe.SCENARIOS), 18)
        self.assertEqual([r["case"]
                         for r in self.probe.history], list(probe.SCENARIOS))
        self.assertEqual(self.burst.await_count, 18)
        self.assertEqual(sum(c.kwargs["paired"]
                         for c in self.burst.await_args_list), 9)
        self.assertEqual(sum(c.kwargs["enable"]
                         for c in self.burst.await_args_list), 6)
        self.assertEqual({c.args[1] for c in self.burst.await_args_list}, {
                         "default", "0x81", "0x21"})
        self.assertTrue(
            all(c.args[2] == 30 for c in self.burst.await_args_list))
        self.assertFalse(self.room.use_test_temperature)
        self.assertEqual(self.clock, 100 + 18 * 600 + 6 * 4)
        for case in self.probe.history:
            self.assertEqual([p["elapsed_s"]
                             for p in case["polls"]], list(probe.SAMPLES))
            self.assertIn("no observed change", case["result"])
        self.assertEqual(self.probe.attributes["completed"], 18)
        self.assertLess(len(json.dumps(self.probe.attributes).encode()), 16384)
        self.release.assert_not_awaited()
        self.notify.assert_not_awaited()
        self.assertEqual(self.ac.target_temperature, 23)

    async def test_selected_and_positive_observations_with_lost_release_reply(self):
        self.probe.selection = "0x21 / enable / single"
        self.probe.pair_delay = 1.22
        self.probe.enable_delay = .5
        self.room.test_temperature_f = 80
        active = state(follow_me=True, indoor_temperature=26.5)
        self.read.side_effect = (
            [state()] + [active] * 7 + [None, state(), state(), state()]) * 2
        self.hz.side_effect = ([0] + [42] * 6 + [0, 0]) * 2
        self.release.side_effect = TimeoutError("private")
        case = await self.run_cases()
        self.assertEqual(self.burst.await_count, 2)
        self.assertEqual(self.burst.await_args.args[1:], ("0x21", 26.5))
        self.assertEqual(self.burst.await_args.kwargs["enable_delay"], .5)
        self.assertEqual(case["encoded_f"], 79.7)
        self.assertIn("6 matching", case["result"])
        self.assertIn("compressor started", case["result"])
        self.assertIn("flag on", case["result"])
        self.assertEqual(self.release.await_count, 2)
        self.assertEqual(case["cleanup"], "AC reports Follow Me off")
        self.assertTrue(self.probe.attributes["verified"])
        self.notify.assert_awaited_once()
        self.assertNotIn("private", json.dumps(case))

    async def test_never_claim_match_if_the_values_were_close(self):
        self.room.test_temperature_f = 68
        self.hz.return_value = None
        case = await self.run_cases()
        self.assertIn("no observed change", case["result"])
        self.assertEqual(self.hz.await_count, 2)

    async def test_preflight_guards(self):
        for obj, key, value in ((self.room, "automatic", True), (self.room, "owns_follow_me", True),
                                (self.ac, "_follow_me",
                                 True), (self.ac, "_online", False),
                                (self.ac, "_power_state", False), (self.room,
                                                                   "test_temperature_f", float("nan")),
                                (self.probe, "pair_delay", 0), (self.coord.device, "has_pending_changes", True)):
            with self.subTest(key=key), patch.object(obj, key, value):
                self.assertFalse(self.probe.start(True))
        self.read.assert_not_awaited()
        for response in (state(follow_me=True), state(error_code=1), state(power_on=False),
                         state(operational_mode=AC.OperationalMode.HEAT), state(target_temperature=22)):
            self.read.return_value = response
            await self.run_cases(True)
        self.release.assert_not_awaited()
        self.burst.assert_not_awaited()

    async def test_recover_baseline_and_skip_overdue_polls(self):
        self.read.side_effect = [
            None, state(), state()] + [None] * 4 + [state()] * 8
        self.hz.side_effect = [32, 0] + [0] * 6
        case = await self.run_cases()
        self.assertEqual(case["before"]["compressor_hz"], 0)
        self.burst.assert_awaited_once()
        self.assertEqual([g["failed_reads"] for g in case["gaps"]], [1, 4])
        self.assertEqual(case["polls"][0]["elapsed_s"], 45)
        self.assertEqual(case["missed_samples_s"], [30])
        self.assertEqual(case["polls"][-1]["elapsed_s"], 600)
        self.assertTrue(case["complete"])

    async def test_ac_unavailable_temporarily_does_not_cancel(self):
        async def offline(deadline):
            self.ac._online = False
            self.probe.check_poll()
            await self.advance(deadline)
            self.ac._online = True
        self.probe._wait_until = offline
        case = await self.run_cases()
        self.assertTrue(case["complete"])
        self.burst.assert_awaited_once()

    async def test_disconnect_mid_pair_retries_twice_only_after_observation(self):
        self.burst.side_effect = None
        self.burst.return_value = [
            dict(kind="enable", offset_ms=0, status="connection lost")]
        case = await self.run_cases()
        self.assertEqual(self.burst.await_count, 3)
        self.assertEqual([r["attempt"] for r in self.probe.history], [1, 2, 3])
        self.assertEqual(self.probe.attributes["retries"], 2)
        self.assertEqual(self.clock, 100 + 3 * 600)
        self.assertIn("retry limit", case["result"])
        self.notify.assert_not_awaited()
        self.assertIn("incomplete burst", case["result"])
        self.assertIn("No temperature report sent", case["result"])
        self.assertIn("incomplete", self.probe.status)
        self.assertEqual(self.probe.attributes["completed"], 0)

    async def test_permanent_failure_aborts_and_releases_lock(self):
        self.read.return_value = None
        case = await self.run_cases(True)
        self.assertIn("did not reconnect", case["result"])
        self.assertFalse(self.coord._lock.locked())
        self.assertEqual(self.clock, 100 + probe.RECOVERY_SECONDS)
        self.burst.assert_not_awaited()
        self.release.assert_not_awaited()

    async def test_retry_only_after_other_cases_and_replace_incomplete_summary(self):
        async def first_disconnect(*args, **kwargs):
            if self.burst.await_count == 1:
                return [dict(kind="enable", offset_ms=0, status="connection lost")]
            return await self.transmit(*args, **kwargs)
        self.burst.side_effect = first_disconnect
        self.read.side_effect = [state(), None, None] + [state()] * 160
        await self.run_cases(True)
        self.assertEqual(self.burst.await_count, 19)
        self.assertEqual([r["case"] for r in self.probe.history],
                         [*probe.SCENARIOS, probe.SCENARIOS[0]])
        self.assertEqual(self.probe.attributes["completed"], 18)
        self.assertEqual(self.probe.attributes["incomplete_bursts"], [])
        self.assertEqual(len(self.probe.attributes["results"]), 18)
        self.assertEqual(self.probe.history[0]["gaps"][0]["failed_reads"], 2)
        self.assertTrue(self.probe.history[-1]["complete"])

    async def test_repeated_win_stops_full_run_and_notifies_once_across_reload(self):
        store = AsyncMock()
        store.async_load.return_value = None
        with patch.object(probe, "probe_store", return_value=store):
            await self.probe.async_load("example")
        active = state(indoor_temperature=30, follow_me=True)
        # Return to intake sensing and idle without needing an explicit release.
        self.read.side_effect = ([state()] + [active] * 4 + [state()] * 5) * 2
        self.hz.side_effect = ([0, 31, 43, 43, 41, 0, 0, 0, 0]) * 2
        case = await self.run_cases(True)
        self.assertEqual(self.burst.await_count, 2)
        first, second = self.burst.await_args_list
        self.assertEqual(first.args, second.args)
        for key in ("enable", "paired", "enable_delay", "pair_delay"):
            self.assertEqual(first.kwargs[key], second.kwargs[key])
        self.assertEqual([r["phase"]
                         for r in self.probe.history], ["test", "verify"])
        self.assertEqual({r["case"]
                         for r in self.probe.history}, {probe.SCENARIOS[0]})
        self.assertEqual(case["level"], "Verified")
        self.assertEqual(
            self.probe.attributes["winning_combination"], probe.SCENARIOS[0])
        self.assertEqual(self.probe.attributes["completed"], 1)
        self.assertEqual(
            self.probe.attributes["notifications"]["home_assistant"], "created")
        self.assertEqual(self.clock, 100 + 2 * 660)
        self.assertIn("Verified", self.probe.status)
        store.async_load.return_value = store.async_save.await_args.args[0]
        reloaded = probe.FollowMeProbe(self.coord, self.ac)
        with patch.object(probe, "probe_store", return_value=store):
            await reloaded.async_load("example")
        self.assertTrue(reloaded.attributes["verified"])
        self.assertFalse(reloaded.running)
        self.notify.assert_awaited_once_with(
            self.coord.hass, "example", {}, case)

    async def test_failed_confirmation_resumes_remaining_combinations(self):
        active = state(indoor_temperature=30)
        self.read.side_effect = [state()] + [active] * 4 + [state()] * 160
        self.hz.side_effect = [0] + [41] * 4 + [0] * 160
        await self.run_cases(True)
        self.assertEqual([r["case"] for r in self.probe.history], [
                         probe.SCENARIOS[0], *probe.SCENARIOS])
        self.assertIn("Repeat inconclusive",
                      self.probe.attributes["results"][0])
        self.assertEqual(self.probe.attributes["completed"], 18)
        self.assertFalse(self.probe.attributes["verified"])
        self.notify.assert_not_awaited()

    async def test_retry_an_interrupted_verification_at_end(self):
        active = state(follow_me=True)
        cycle = [state()] + [active] * 4 + [state()] * 5
        self.read.side_effect = cycle + [state()] * (18 * 8) + cycle
        hz = [0, 30, 30, 30, 30, 0, 0, 0, 0]
        self.hz.side_effect = hz + [0] * (18 * 7) + hz

        async def drop_second(*args, **kwargs):
            if self.burst.await_count == 2:
                return [dict(kind="report", offset_ms=0, status="connection lost")]
            return await self.transmit(*args, **kwargs)
        self.burst.side_effect = drop_second
        last = await self.run_cases(True)
        self.assertEqual(last["level"], "Verified")
        self.assertEqual(last["phase"], "verify")
        self.assertEqual(last["attempt"], 2)
        self.assertEqual(self.burst.await_count, 20)
        self.assertEqual(self.probe.attributes["incomplete_bursts"], [])
        self.notify.assert_awaited_once()

    async def test_return_to_idle_timeout_stops_without_success(self):
        active = state(indoor_temperature=30)
        self.read.side_effect = [state()] + [active] * 6 + [state()] * 12
        self.hz.side_effect = [0] + [41] * 16
        case = await self.run_cases(True)
        self.assertIn("return to idle", self.probe.status)
        self.assertEqual(len(case["after_release"]), 10)
        self.burst.assert_awaited_once()
        self.notify.assert_not_awaited()

    async def test_missing_telemetry_or_flag_alone_cannot_verify_cooling(self):
        for telemetry in (0, None, 40):
            self.hz.return_value = telemetry
            self.read.side_effect = [state()] * (2 if telemetry is None else 1) + [
                state(follow_me=True)] * 6 + [state()]
            case = await self.run_cases()
            self.assertEqual(case["level"], "Accepted")
            self.assertFalse(self.probe.attributes["verified"])
        self.assertEqual(self.burst.await_count, 3)
        self.notify.assert_not_awaited()

    async def test_recovered_compressor_reads_qualify_despite_temporary_drops(self):
        active = state(indoor_temperature=30)
        self.read.side_effect = [
            state()] + ([state()] + [active] * 5 + [state()] * 4) * 2
        self.hz.side_effect = [TimeoutError()] + \
            ([0, None, None, 31, 42, 31, 0, 0, 0]) * 2
        case = await self.run_cases()
        self.assertEqual(case["level"], "Verified")
        self.notify.assert_awaited_once()

    async def test_long_disconnect_during_observation_blocks_later_writes(self):
        self.read.side_effect = [state()] + [None] * 12
        case = await self.run_cases(True)
        self.assertIn("did not reconnect", case["result"])
        self.assertIn("Unverified", case["cleanup"])
        self.burst.assert_awaited_once()
        self.release.assert_not_awaited()

    async def test_changed_target_at_reconnect_blocks_new_writes(self):
        self.read.side_effect = [state(), None, state(
            target_temperature=22), state(target_temperature=22)]
        await self.run_cases(True)
        self.assertIn("target", self.probe.status)
        self.burst.assert_awaited_once()
        self.release.assert_not_awaited()

    async def test_stop_during_reconnect(self):
        self.read.return_value = None
        self.probe._wait_until = probe.FollowMeProbe._wait_until.__get__(
            self.probe)
        self.assertTrue(self.probe.start(True))
        await asyncio.sleep(0)
        self.assertFalse(self.coord._lock.locked())
        await asyncio.wait_for(self.probe.stop(), 1)
        self.assertEqual(self.probe.status, "Stopped by user")
        self.burst.assert_not_awaited()

    async def test_no_control_after_manual_intervention(self):
        async def intervene(deadline):
            self.assertFalse(self.coord._lock.locked())
            self.coord.device.has_pending_changes = True
            self.probe.interrupt()
            await self.advance(deadline)
        self.probe._wait_until = intervene
        await self.run_cases(True)
        self.assertEqual(self.probe.status, "AC controls changed")
        self.burst.assert_awaited_once()
        self.release.assert_not_awaited()

    async def test_no_next_case_on_failed_release_or_lingering_reading(self):
        for flag in (True, False):
            self.read.side_effect = [
                state()] + [state(indoor_temperature=30, follow_me=flag)] * 8
            case = await self.run_cases(True)
            self.assertFalse(case.get("complete"))
            self.assertEqual(case["index"], 1)
            self.assertIn(
                "unverified" if flag else "still reports", case["result"])
        self.assertEqual(self.burst.await_count, 2)
        self.release.assert_awaited_once()

    async def test_history_restart_and_retention(self):
        saved = AsyncMock()
        old = [dict(run="old", result="Running", total=1,
                    case="old")] * (probe.HISTORY_LIMIT + 1)
        saved.async_load.return_value = {"history": old, "running": True}
        with patch.object(probe, "probe_store", return_value=saved):
            await self.probe.async_load("entry")
        self.assertIn("Interrupted", self.probe.status)
        self.assertFalse(self.probe.running)
        self.burst.assert_not_awaited()
        await self.run_cases()
        data = saved.async_save.await_args.args[0]
        self.assertEqual(len(data["history"]), probe.HISTORY_LIMIT)
        self.assertFalse(data["running"])
        self.assertEqual(len(self.probe.attributes["results"]), 1)
        self.assertNotIn("192.0.2.1", json.dumps(data))
