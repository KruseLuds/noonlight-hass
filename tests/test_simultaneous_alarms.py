"""Alarms that are created or cancelled at the same time never mix.

Uses the fake Noonlight server of test_cancel_alarm.py. It accepts every valid
token in both environments, so a mix-up shows as an alarm in the wrong one.
"""
import asyncio
from datetime import timedelta

import pytest

from test_cancel_alarm import SANDBOX, Harness, run


def sandbox_test(h, n):
    return n.create_alarm(alarm_types=["police"], alarm_cause="Test", api_endpoint_override=h.url(SANDBOX),
                          server_token_override="SBTOKEN")


def created(h):
    """{alarm_cause: event} of the created alarms."""
    return {d["alarm_cause"]: d for t, d in h.events if t == "noonlight_alarm_created"}


def requests_to(h, end):
    """(environment, token, body) of each request to an endpoint, in order."""
    return [("sandbox" if SANDBOX in path else "production", (token or "").removeprefix("Bearer "), body)
            for path, token, body in h.fake.requests if path.endswith(end)]


async def created_at_noonlight(h, count):
    """Wait until the fake server has created this many alarms."""
    async with asyncio.timeout(5):
        while h.fake.alarms < count:
            await asyncio.sleep(0.01)


def cause(body):
    return body["instructions"]["entry"].removeprefix("Alarm cause is ").rstrip(".")


@pytest.mark.parametrize("real_first", [True, False])
def test_real_alarm_and_sandbox_test_at_the_same_time(tmp_path, real_first):
    """The real alarm waits for its token while the test is sent."""
    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration()
            h.fake.delay = 0.2
            calls = [lambda: n.create_alarm(alarm_types=["police"], alarm_cause="Real"),
                     lambda: sandbox_test(h, n)]
            tasks = [asyncio.create_task(call()) for call in (calls if real_first else reversed(calls))]
            assert all(await asyncio.gather(*tasks))
            await h.hass.async_block_till_done()
            sent = {cause(body): (env, token) for env, token, body in requests_to(h, "/alarms")}
            assert sent == {"Real": ("production", "TOKEN1"), "Test": ("sandbox", "SBTOKEN")}

            # The recorded routes and tokens belong to the right alarms too.
            h.fake.delay = 0
            for name in ("Real", "Test"):
                assert await n.cancel_alarm(created(h)[name]["alarm_id"])
            assert [r[:2] for r in requests_to(h, "/status")] == [("production", "TOKEN1"), ("sandbox", "SBTOKEN")]
    run(go())


@pytest.mark.parametrize("second", ["production", "sandbox"])
def test_secondary_contact_goes_to_its_own_alarm(tmp_path, second):
    """The second alarm is created while the route of the first one is being saved."""
    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration(**h.config(name2="Backup", phone2="15555550200"))
            save = n._async_save_alarm_routes

            async def slow_save():
                await asyncio.sleep(0.2)
                return await save()
            n._async_save_alarm_routes = slow_save
            first = asyncio.create_task(n.create_alarm(alarm_types=["police"], alarm_cause="Real"))
            await created_at_noonlight(h, 1)
            assert await (sandbox_test(h, n) if second == "sandbox"
                          else n.create_alarm(alarm_types=["fire"], alarm_cause="Fire"))
            assert await first
            await h.hass.async_block_till_done()
            other = "Test" if second == "sandbox" else "Fire"
            ids = {name: event["alarm_id"] for name, event in created(h).items()}
            assert ids == {"Real": "A1", other: "A2"}
            people = {path.split("/")[-2]: ("sandbox" if SANDBOX in path else "production", token)
                      for path, token, _ in h.fake.requests if path.endswith("/people")}
            assert people == {"A1": ("production", "Bearer TOKEN1"),
                              "A2": ("sandbox", "Bearer SBTOKEN") if second == "sandbox"
                              else ("production", "Bearer TOKEN2")}
    run(go())


def test_two_real_alarms_remember_their_own_token(tmp_path):
    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration()
            assert await asyncio.gather(*(n.create_alarm(alarm_types=[kind], alarm_cause=kind)
                                          for kind in ("police", "fire", "medical"))) == [True] * 3
            await h.hass.async_block_till_done()
            sent = {cause(body): token for _, token, body in requests_to(h, "/alarms")}
            assert sorted(sent.values()) == ["TOKEN1", "TOKEN2", "TOKEN3"]
            assert {name: n._alarm_tokens[event["alarm_id"]][0] for name, event in created(h).items()} == sent
    run(go())


def test_token_renewed_for_a_cancel_does_not_reach_a_test_alarm(tmp_path):
    """A cancel that renews its token while a sandbox alarm adds its contact."""
    async def go():
        async with Harness(tmp_path) as h:
            h.fake.token_lifetime = timedelta(minutes=1)    # so that the cancel renews it
            n = await h.integration(**h.config(name2="Backup", phone2="15555550200"))
            assert await n.create_alarm(alarm_types=["police"], alarm_cause="Real")
            await h.hass.async_block_till_done()
            save = n._async_save_alarm_routes

            async def slow_save():
                await asyncio.sleep(0.2)
                return await save()
            n._async_save_alarm_routes = slow_save
            test = asyncio.create_task(sandbox_test(h, n))
            await created_at_noonlight(h, 2)
            assert await n.cancel_alarm(created(h)["Real"]["alarm_id"])
            assert h.fake.issued == 2 and await test
            assert requests_to(h, "/people")[-1][:2] == ("sandbox", "SBTOKEN")
    run(go())
