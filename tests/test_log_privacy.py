"""Nothing private may reach the Home Assistant log, at any log level.

Uses the fake Noonlight server of test_cancel_alarm.py.
"""
import logging
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web

from test_cancel_alarm import Harness, integ, run

# Every value is unique, so that finding one in the log means it was leaked.
PRIVATE = {
    "id": "private-client-id", "secret": "private-client-secret", "pin": "907351",
    "name": "Private Owner", "phone": "15555550123", "name2": "Private Backup", "phone2": "15555550124",
    "address1": "77 Private Street", "address2": "Unit 7731", "city": "Privateville", "zip": "90735",
    "instructions": "Private gate code 4471", "latitude": 12.345678, "longitude": -98.765432,
}


def assert_nothing_private(caplog, *more):
    text = caplog.text + "".join(str(record.args) for record in caplog.records)
    leaked = [value for value in (*map(str, PRIVATE.values()), *more) if value in text]
    assert not leaked, f"in the log: {leaked}"


def test_setup_and_unload(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)

    async def go():
        async with Harness(tmp_path) as h:
            h.hass.config_entries = SimpleNamespace(
                async_forward_entry_setups=AsyncMock(),
                async_unload_platforms=AsyncMock(return_value=True))
            entry = SimpleNamespace(entry_id="ENTRY1", data=h.config(**PRIVATE), options={},
                                    add_update_listener=lambda listener: None,
                                    async_on_unload=lambda func: None)
            assert await integ.async_setup_entry(h.hass, entry)
            assert await integ.async_unload_entry(h.hass, entry)
    run(go())
    assert_nothing_private(caplog)
    assert caplog.text.count("ENTRY1") == 2         # both still say which entry


def test_yaml_import(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)

    async def go():
        async with Harness(tmp_path) as h:
            init = AsyncMock()
            h.hass.config_entries = SimpleNamespace(flow=SimpleNamespace(async_init=init))
            config = h.config(**PRIVATE)
            assert await integ.async_setup(h.hass, {"noonlight": config})
            await h.hass.async_block_till_done()
            assert init.await_args.kwargs["data"] == config     # the import still gets all of it
    run(go())
    assert_nothing_private(caplog)
    assert "config fields" in caplog.text


@pytest.mark.parametrize("answer, status, expected", [
    ({"token": "PRIVATETOKEN", "expires_at": "2099-01-01"}, 200, "HTTP 200, fields: ['expires_at', 'token']"),
    ({"error": "unknown private-client-id"}, 403, "HTTP 403, fields: ['error'], no usable token"),
    ({"token": "PRIVATETOKEN", "expires": "2099-01-01"}, 403, "HTTP 403, fields: ['expires', 'token']"),
    ({"token": ["PRIVATETOKEN"], "expires": "2099-01-01"}, 200, "fields: ['expires', 'token'], no usable token"),
    (["PRIVATETOKEN"], 200, "HTTP 200, list"),
    ("PRIVATETOKEN", 200, "HTTP 200, str"),
    ("PRIVATETOKEN expires soon", 200, "HTTP 200, str"),
    (None, 200, "HTTP 200, NoneType"),
    ("PRIVATETOKEN", 500, "HTTP 500 from the token endpoint"),
])
def test_unexpected_token_response(tmp_path, caplog, answer, status, expected):
    """Logged as an error, so it is in the log with the default settings too."""
    async def go():
        async with Harness(tmp_path) as h:
            async def token(request):
                return web.json_response(answer, status=status)
            app = web.Application()
            app.router.add_post("/token", token)
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]
            n = await h.integration(**h.config(**{**PRIVATE, "token_endpoint": f"http://127.0.0.1:{port}/token"}))
            with patch.object(integ, "TOKEN_RETRY_PAUSE", timedelta(0)):
                assert not await n.check_api_token(force_renew=True)
            await runner.cleanup()
    run(go())
    assert_nothing_private(caplog, "PRIVATETOKEN")
    assert expected in caplog.text


def test_alarm_and_cancel(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)

    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration(**h.config(**PRIVATE))
            assert await n.create_alarm(alarm_types=["police"], alarm_cause="Test")
            await h.hass.async_block_till_done()
            alarm_id = h.events[-1][1]["alarm_id"]
            assert not await n.cancel_alarm(alarm_id)            # the fake server refuses this PIN
            assert await n.cancel_alarm(alarm_id, pin="1234")
    run(go())
    assert_nothing_private(caplog, "TOKEN1")
