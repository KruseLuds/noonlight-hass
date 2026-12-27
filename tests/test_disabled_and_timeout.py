"""No alarm from a disabled integration, and no long wait for a token.

Uses the fake Noonlight server of test_cancel_alarm.py.
"""
import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryDisabler

from test_cancel_alarm import SANDBOX, Harness as BaseHarness, integ, run
from test_config_flow_phone import DISPATCH, run_flow_test, to_dispatch_step


class Harness(BaseHarness):
    """Runs the real setup, unload and actions with a stand-in for the config entry."""

    async def setup(self):
        self.entry = SimpleNamespace(entry_id="ENTRY", data=self.config(), options={}, disabled_by=None,
                                     add_update_listener=lambda listener: None,
                                     async_on_unload=lambda func: None)
        self.entries = {"ENTRY": self.entry}
        self.hass.config_entries = SimpleNamespace(
            async_forward_entry_setups=AsyncMock(), async_unload_platforms=AsyncMock(return_value=True),
            async_get_entry=self.entries.get)
        assert await integ.async_setup_entry(self.hass, self.entry)

    async def unload(self):
        assert await integ.async_unload_entry(self.hass, self.entry)

    async def call(self, action, **data):
        await self.hass.services.async_call("noonlight", action, data, blocking=True)
        await self.hass.async_block_till_done()

    async def disable(self):
        self.entry.disabled_by = ConfigEntryDisabler.USER    # Home Assistant does this first
        await self.unload()

    async def remove(self):
        await self.unload()
        del self.entries["ENTRY"]


@pytest.mark.parametrize("how", ["disable", "remove"])
@pytest.mark.parametrize("extra", [{}, {"server_token_override": "SBTOKEN", "sandbox": True}])
def test_nothing_is_dispatched_once_disabled_or_removed(tmp_path, how, extra):
    async def go():
        async with Harness(tmp_path) as h:
            await h.setup()
            data = {"service": "police", "alarm_cause": "Front door", **extra}
            if data.pop("sandbox", None):
                data["api_endpoint"] = h.url(SANDBOX)
            await h.call("create_alarm", **data)
            assert h.fake.alarms == 1                       # it works while enabled
            await getattr(h, how)()
            requests = len(h.fake.requests)
            await h.call("create_alarm", **data)
            assert h.fake.alarms == 1 and len(h.fake.requests) == requests
            event, failed = h.events[-1]
            assert event == "noonlight_alarm_failed" and "disabled or removed" in failed["error"]
            assert failed["alarm_cause"] == "Front door" and failed["services"] == ["police"]
    run(go())


def test_disabled_while_the_token_is_being_renewed(tmp_path):
    async def go():
        async with Harness(tmp_path) as h:
            await h.setup()
            h.fake.delay = 0.3
            alarm = asyncio.create_task(h.call("create_alarm", service="police"))
            await asyncio.sleep(0.1)
            await h.disable()
            await alarm
            assert h.fake.issued == 1 and h.fake.alarms == 0
            assert h.events[-1][0] == "noonlight_alarm_failed"
    run(go())


def test_alarm_during_a_reload_is_not_lost(tmp_path):
    async def go():
        async with Harness(tmp_path) as h:
            await h.setup()
            await h.unload()                                # still enabled: about to be set up again
            await h.call("create_alarm", service="police")
            assert h.fake.alarms == 1
            assert await integ.async_setup_entry(h.hass, h.entry)
            await h.call("create_alarm", service="police")
            assert h.fake.alarms == 2
    run(go())


def test_enabling_it_again_dispatches_again(tmp_path):
    async def go():
        async with Harness(tmp_path) as h:
            await h.setup()
            await h.disable()
            h.entry.disabled_by = None
            assert await integ.async_setup_entry(h.hass, h.entry)
            await h.call("create_alarm", service="police")
            assert h.fake.alarms == 1
    run(go())


def test_an_active_alarm_can_still_be_cancelled_after_disabling(tmp_path):
    async def go():
        async with Harness(tmp_path) as h:
            await h.setup()
            await h.call("create_alarm", service="police")
            alarm_id = h.events[-1][1]["alarm_id"]
            await h.disable()
            await h.call("cancel_alarm", alarm_id=alarm_id)
            assert h.events[-1][0] == "noonlight_alarm_canceled"
    run(go())


def test_with_the_config_entries_of_home_assistant(tmp_path):
    """The same through Home Assistant's own disable and remove."""
    async def body(hass, flow):
        r = await to_dispatch_step(flow)
        await flow.async_configure(r["flow_id"], {**DISPATCH, "phone": "18135550100", "phone2": ""})
        entry = hass.config_entries.async_entries("noonlight")[0]
        dispatch = AsyncMock(return_value=SimpleNamespace(id="A1", status="ACTIVE"))
        with patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock()), \
             patch.object(integ, "async_get_clientsession", lambda hass: None), \
             patch.object(integ.nl.NoonlightClient, "create_alarm", dispatch), \
             patch.object(integ.NoonlightIntegration, "check_api_token", AsyncMock(return_value=True)):
            assert await integ.async_setup_entry(hass, entry)

            async def alarms():
                await hass.services.async_call("noonlight", "create_alarm", {"service": "police"}, blocking=True)
                return dispatch.await_count
            assert await alarms() == 1
            await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
            assert await alarms() == 1
            await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
            assert await alarms() == 2
            await hass.config_entries.async_remove(entry.entry_id)
            assert await alarms() == 2
    run_flow_test(tmp_path, body)


def test_token_endpoint_that_misses_one_request_does_not_lose_the_alarm(tmp_path):
    async def go():
        async with Harness(tmp_path) as h:
            await h.setup()
            h.fake.delay = 3
            with patch.object(integ, "TOKEN_REQUEST_TIMEOUT", timedelta(seconds=0.5), create=True):
                alarm = asyncio.create_task(h.call("create_alarm", service="police"))
                await asyncio.sleep(0.2)                    # the first request hangs
                h.fake.delay = 0
                start = asyncio.get_running_loop().time()
                await alarm
            assert asyncio.get_running_loop().time() - start < 2
            assert h.events[-1][0] == "noonlight_alarm_created" and h.fake.alarms == 1
    run(go())


def test_token_endpoint_that_hangs_fails_the_alarm_in_time(tmp_path):
    async def go():
        async with Harness(tmp_path) as h:
            await h.setup()
            h.fake.delay = 3
            loop = asyncio.get_running_loop()
            start = loop.time()
            with patch.object(integ, "TOKEN_REQUEST_TIMEOUT", timedelta(seconds=0.3), create=True):
                await h.call("create_alarm", service="police")
            assert loop.time() - start < 2
            event, failed = h.events[-1]
            assert event == "noonlight_alarm_failed" and "token renewal failed" in failed["error"]
            assert h.fake.alarms == 0
            h.fake.delay = 0
            await h.call("create_alarm", service="police")  # the next one is not affected
            assert h.fake.alarms == 1
    run(go())
