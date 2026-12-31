"""Token requests that hang, lose their connection or bring an odd expiry.

Every way to request a token gets the same treatment: creating an alarm, both
renewals of a cancel, and the renewal for sensor events. Uses the fake Noonlight
server of test_cancel_alarm.py.
"""
import asyncio
import gc
from datetime import timedelta
from itertools import count
from unittest.mock import patch

import pytest
from aiohttp import web

import homeassistant.util.dt as dt_util
from test_cancel_alarm import FakeNoonlight, Harness as BaseHarness, created_id, integ, run


LIMIT = 0.6     # seconds instead of 20


# Answers that must not count, although they have all the fields. The fake server
# would accept what the integration makes of these tokens, so that an alarm goes
# out if one of them slips through.
BAD_ANSWERS = {
    "forbidden": (403, "FORBIDDEN"),
    "empty": (200, None),
    "blank": (200, " \t "),
    "boolean": (200, True),
    "number": (200, 12345),
}


class FlakyBroker(FakeNoonlight):
    """Its token endpoint has one kind of trouble after the other, then works."""

    def __init__(self):
        super().__init__()
        self.troubles = []
        self.asked = 0               # token requests, answered or not
        self.asked_again = asyncio.Event()
        self.over = asyncio.Event()  # lets hanging requests go at the end
        self.expires = None          # function that makes the expiry to answer
        self.valid_tokens |= {"FORBIDDEN", "None", "Bearer", "True", "12345"}

    async def token(self, request):
        self.asked += 1
        if self.troubles:
            trouble = self.troubles.pop(0)
            if trouble == "hang":
                self.asked_again.set()
                await self.over.wait()
            elif trouble == "slow":   # answers after the next request has arrived
                self.asked_again.clear()
                await self.asked_again.wait()
            elif trouble == "lost":
                request.transport.abort()
                self.asked_again.set()
                return web.Response()
            elif trouble == "cut off":
                resp = web.StreamResponse(headers={"Content-Type": "application/json", "Content-Length": "100"})
                await resp.prepare(request)
                await resp.write(b'{"token": ')
                request.transport.close()
                return resp
            elif trouble == "late":   # needs more than the time of one try
                self.asked_again.set()
                await asyncio.sleep(1.4 * LIMIT)
            elif trouble == "proxy error":
                return web.Response(status=503, content_type="text/html", text="<h1>Try again later</h1>")
            elif trouble == "too many":
                return web.json_response({"error": "slow down"}, status=429)
            elif trouble in BAD_ANSWERS:
                self.asked_again.set()
                status, token = BAD_ANSWERS[trouble]
                expires = (dt_util.utcnow() + timedelta(hours=24)).isoformat()
                return web.json_response({"token": token, "expires": expires}, status=status)
            elif trouble == "refused":
                self.asked_again.set()
                return web.json_response({"error": "unknown client"}, status=403)
        self.asked_again.set()
        if self.expires is None:
            return await super().token(request)
        self.issued += 1
        self.valid_tokens.add(f"TOKEN{self.issued}")
        return web.json_response({"token": f"TOKEN{self.issued}", "expires": self.expires()})

    def trouble(self, *troubles):
        self.troubles, self.asked = list(troubles), 0


class Harness(BaseHarness):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.fake = FlakyBroker()

    async def __aenter__(self):
        # As in production, one cancel request may take as long as one try.
        self.limits = [patch.object(integ, name, timedelta(seconds=seconds), create=True) for name, seconds in (
            ("TOKEN_REQUEST_TIMEOUT", LIMIT), ("CANCEL_REQUEST_TIMEOUT", LIMIT), ("TOKEN_RETRY_PAUSE", 0.01))]
        for limit in self.limits:
            limit.start()
        return await super().__aenter__()

    async def __aexit__(self, *exc):
        self.fake.over.set()
        self.fake.asked_again.set()
        await super().__aexit__(*exc)
        for limit in self.limits:
            limit.stop()


async def create(h, n):
    return lambda: n.create_alarm(alarm_types=["police"])


async def cancel(h, n):
    """The token of the alarm is about to expire."""
    h.fake.token_lifetime = timedelta(minutes=1)
    assert await n.create_alarm(alarm_types=["police"])
    alarm_id = await created_id(h)
    return lambda: n.cancel_alarm(alarm_id)


async def cancel_after_401(h, n):
    """The token of the alarm looks good, but Noonlight refuses it."""
    assert await n.create_alarm(alarm_types=["police"])
    alarm_id = await created_id(h)
    h.fake.valid_tokens.discard("TOKEN1")
    return lambda: n.cancel_alarm(alarm_id)


async def sensor_events(h, n):
    assert await n.create_alarm(alarm_types=["police"])
    alarm_id = await created_id(h)
    return lambda: n._async_renew_alarm_token(alarm_id)


every_way = pytest.mark.parametrize("way", [create, cancel, cancel_after_401, sensor_events])


@every_way
@pytest.mark.parametrize("trouble", ["hang", "lost", "cut off", "proxy error", "too many"])
def test_every_token_request_gets_a_second_try(tmp_path, way, trouble):
    async def go():
        async with Harness(tmp_path) as h:
            request = await way(h, await h.integration())
            h.fake.trouble(trouble)
            assert await request()
            assert h.fake.asked == 2
    run(go())


@every_way
@pytest.mark.parametrize("second", ["hang", "lost", "refused", *BAD_ANSWERS])
def test_slow_first_try_still_counts(tmp_path, way, second):
    """An endpoint that always needs longer than the limit of one try works."""
    async def go():
        async with Harness(tmp_path) as h:
            request = await way(h, await h.integration())
            h.fake.trouble("slow", second)
            result = await request()
            assert result and h.fake.asked == 2
            used = result if way is sensor_events else [auth for _, auth, _ in h.fake.requests if auth][-1]
            assert used.removeprefix("Bearer ") == f"TOKEN{h.fake.issued}"
    run(go())


@every_way
def test_second_try_may_use_the_time_the_first_one_left(tmp_path, way):
    async def go():
        async with Harness(tmp_path) as h:
            request = await way(h, await h.integration())
            h.fake.trouble("lost", "late")
            assert await request()
            assert h.fake.asked == 2
    run(go())


@every_way
@pytest.mark.parametrize("trouble", ["hang", "lost", "proxy error"])
def test_two_failed_tries_fail_in_time(tmp_path, way, trouble):
    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration()
            request = await way(h, n)
            h.fake.trouble(*[trouble] * 5)
            before, loop = len(h.events), asyncio.get_running_loop()
            start = loop.time()
            assert not await request()
            assert loop.time() - start < 5 and h.fake.asked == 2
            await h.hass.async_block_till_done()
            failed = h.events[before:]
            if way is sensor_events:
                assert not failed           # the alarm itself is not affected
            else:
                assert [event for event, _ in failed] == ["noonlight_alarm_failed"]
                assert "token renewal" in failed[0][1]["error"]
            h.fake.trouble()
            if way is not sensor_events:
                assert await request()      # the next one is not affected
    run(go())


@every_way
@pytest.mark.parametrize("answer", ["refused", *BAD_ANSWERS])
def test_an_answer_without_a_good_token_is_final(tmp_path, way, answer):
    """It fails the request, and the endpoint is not asked again."""
    async def go():
        async with Harness(tmp_path) as h:
            request = await way(h, await h.integration())
            before = len(h.events)
            h.fake.trouble(answer, answer)
            assert not await request()
            assert h.fake.asked == 1
            await h.hass.async_block_till_done()
            if way is not sensor_events:
                [(event, data)] = h.events[before:]
                assert event == "noonlight_alarm_failed" and "token renewal" in data["error"]
    run(go())


@pytest.mark.parametrize("troubles", [["hang"], ["slow", "refused"], ["hang", "hang"], ["lost", "lost"]])
def test_no_token_request_goes_on_afterwards(tmp_path, troubles):
    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration()
            h.fake.trouble(*troubles)
            await n.create_alarm(alarm_types=["police"])
            await asyncio.sleep(0.05)
            assert not [t for t in asyncio.all_tasks() if "_async_request_token" in repr(t.get_coro())]
    run(go())


def test_stopped_script_stops_its_token_requests(tmp_path):
    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration()
            h.fake.trouble("hang", "hang")
            alarm = asyncio.create_task(n.create_alarm(alarm_types=["police"]))
            async with asyncio.timeout(5):
                while h.fake.asked < 2:
                    await asyncio.sleep(0.01)
            alarm.cancel()
            await asyncio.wait([alarm])
            await asyncio.sleep(0.05)
            assert alarm.cancelled() and h.fake.alarms == 0
            assert not [t for t in asyncio.all_tasks() if "_async_request_token" in repr(t.get_coro())]
    run(go())


@pytest.mark.parametrize("troubles, cause", [
    (["lost", "hang"], "TimeoutError"),
    (["hang", "lost"], "ServerDisconnectedError"),
    (["hang", "proxy error"], "HTTP 503"),
])
def test_log_names_what_ended_the_last_try(tmp_path, caplog, troubles, cause):
    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration()
            h.fake.trouble(*troubles)
            assert not await n.create_alarm(alarm_types=["police"])
    run(go())
    [record] = [r for r in caplog.records if r.message == "Failed to renew Noonlight token"]
    error = record.exc_info[1]
    assert cause in f"{type(error).__name__}: {error}"


@pytest.mark.parametrize("ending", ["good answer", "no answer", "stopped"])
def test_canceled_requests_have_ended_when_it_returns(tmp_path, ending):
    """Also what goes wrong while they end is looked at, so asyncio logs nothing."""
    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration()
            number, ended, problems = count(1), [], []
            asyncio.get_running_loop().set_exception_handler(lambda loop, context: problems.append(context))
            both = asyncio.Event()

            async def once(endpoint):
                if next(number) == 2:
                    both.set()
                    if ending == "good answer":
                        return {"token": "GOOD", "expires": "2030-01-01T00:00:00Z"}
                try:
                    await h.fake.over.wait()
                except asyncio.CancelledError:
                    await asyncio.sleep(0.05)       # closing the connection
                    ended.append("one")
                    raise RuntimeError("trouble while ending") from None

            n._async_request_token_once = once
            request = asyncio.create_task(n._async_request_token("unused"))
            if ending == "stopped":
                async with asyncio.timeout(5):
                    await both.wait()
                request.cancel()
            [result] = await asyncio.gather(request, return_exceptions=True)
            assert len(ended) == (1 if ending == "good answer" else 2)
            if ending == "good answer":
                assert result["token"] == "GOOD"
            else:
                assert isinstance(result, TimeoutError if ending == "no answer" else asyncio.CancelledError)
            del request, result
            gc.collect()
            await asyncio.sleep(0)
            assert not problems
    run(go())


def test_request_that_does_not_end_cannot_hold_back_an_alarm(tmp_path):
    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration()
            number, problems, loop = count(1), [], asyncio.get_running_loop()
            loop.set_exception_handler(lambda loop, context: problems.append(context))

            async def once(endpoint):
                if next(number) == 2:
                    return {"token": "SBTOKEN", "expires": "2030-01-01T00:00:00Z"}
                while not h.fake.over.is_set():
                    try:
                        await h.fake.over.wait()
                    except asyncio.CancelledError:
                        pass
                raise RuntimeError("trouble long after")

            n._async_request_token_once = once
            start = loop.time()
            with patch.object(integ, "TOKEN_CANCEL_TIMEOUT", timedelta(seconds=0.2), create=True):
                assert await n.create_alarm(alarm_types=["police"])
            assert loop.time() - start < LIMIT + 2 and h.fake.alarms == 1
            h.fake.over.set()
            await asyncio.sleep(0.05)
            gc.collect()
            await asyncio.sleep(0)
            assert not problems
    run(go())


@pytest.mark.parametrize("way, works", [(create, False), (cancel, True)])
def test_endpoint_that_allows_only_its_newest_token(tmp_path, way, works):
    """Not known of any real one. An alarm may fail then, but never silently."""
    async def go():
        async with Harness(tmp_path) as h:
            request = await way(h, await h.integration())
            before = len(h.events)
            h.fake.trouble("slow", "hang")
            valid = h.fake.valid_tokens

            class OnlyLater(set):
                """The token that is issued next is invalid at once: a newer one exists."""

                def add(self, token):
                    h.fake.valid_tokens = valid
            h.fake.valid_tokens = OnlyLater(valid)
            assert await request() is works
            await h.hass.async_block_till_done()
            [(event, data)] = h.events[before:]
            if works:       # it renews once more after a 401
                assert event == "noonlight_alarm_canceled"
            else:
                assert event == "noonlight_alarm_failed" and "Unauthorized" in data["error"]
    run(go())


def without_zone():
    return (dt_util.utcnow() + timedelta(hours=24)).replace(tzinfo=None).isoformat()


@pytest.mark.parametrize("expires, reused", [
    (without_zone, True),
    (lambda: "soon", False),
    (lambda: "2026-13-45T10:00:00Z", False),
    (lambda: None, False),
    (lambda: 1800000000, False),
], ids=["no time zone", "no date", "impossible date", "null", "number"])
def test_odd_expiry_never_stops_an_alarm(tmp_path, expires, reused):
    """The token is good. A cancel only reuses it when its expiry is known."""
    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration()
            h.fake.expires = expires
            for count in (1, 2, 3):
                assert await n.create_alarm(alarm_types=["police"])
                assert h.fake.alarms == h.fake.issued == count
            assert await n.cancel_alarm(await created_id(h))
            assert h.fake.issued == (3 if reused else 4)
    run(go())


def test_expiry_without_a_time_zone_is_utc(tmp_path):
    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration()
            h.fake.expires = lambda: "2030-06-01T12:00:00"
            zone = dt_util.get_default_time_zone()
            dt_util.set_default_time_zone(dt_util.get_time_zone("America/New_York"))
            try:
                assert await n.check_api_token(force_renew=True)
            finally:
                dt_util.set_default_time_zone(zone)
            assert n.access_token_expiry == dt_util.parse_datetime("2030-06-01T12:00:00+00:00")
    run(go())
