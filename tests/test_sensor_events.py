"""Tests for the sensor events sent for a created alarm.

Uses the fake Noonlight server of test_cancel_alarm.py. Every request to the
events endpoint is checked against the rules Noonlight documents for it:
https://docs.noonlight.com/reference/post_alarms-alarm-id-events-1
"""
import asyncio
import re
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import noonlight
import pytest
from aiohttp import web
from homeassistant.config_entries import ConfigEntries
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import category_registry as cr
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers import label_registry as lr
import homeassistant.util.dt as dt_util
from homeassistant.core import callback

from custom_components.noonlight import sensor_events
from test_cancel_alarm import PRODUCTION, SANDBOX, Harness as BaseHarness, run

PLATFORM_V1 = "api.noonlight.com/platform/v1"  # accepts alarms, but no sensor events
DISPATCH_PROXY = "dispatch.example.com/platform/v1"  # "dispatch" in it, still the Platform API

EVENT_TYPES = {"alarm.device.value_changed", "alarm.device.activated_alarm", "alarm.person.activated_alarm"}
ATTRIBUTES = {
    "contact": {"open", "closed"},
    "freeze": {"detected", "cleared"},
    "lock": {"locked", "unlocked"},
    "motion": {"detected", "cleared"},
    "network_connection": {"lost", "established"},
    "smoke": {"detected", "clear"},
    "water_leak": {"detected", "cleared"},
}
DOOR, MOTION, KITCHEN = "binary_sensor.door", "binary_sensor.office_motion", "binary_sensor.kitchen_motion"
SMOKE, CO = "binary_sensor.smoke", "binary_sensor.co"
PANEL = "alarm_control_panel.home"
INTERNET = "binary_sensor.internet"
CLASSES = {DOOR: "door", MOTION: "motion", KITCHEN: "motion", SMOKE: "smoke", CO: "carbon_monoxide",
           INTERNET: "connectivity"}


def check_events(body):
    """Assert that a request body follows Noonlight's documentation."""
    assert isinstance(body, list) and 1 <= len(body) <= 25
    assert all(event not in body[:i] for i, event in enumerate(body)), "events must be unique"
    for event in body:
        assert set(event) == {"event_type", "event_time", "meta"} and event["event_type"] in EVENT_TYPES
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", event["event_time"])
        meta = event["meta"]
        assert set(meta) - {"device_id"} == {  # only the ID is optional
            "attribute", "value", "device_name", "device_model", "device_manufacturer"}
        assert all(isinstance(value, str) and value for value in meta.values())
        assert meta["value"] in ATTRIBUTES[meta["attribute"]]


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(sensor_events, "BATCH_DELAY", 0.05)
    monkeypatch.setattr(sensor_events, "STATUS_INTERVAL", 0.2)
    monkeypatch.setattr(sensor_events, "RETRY_DELAYS", (0.01, 0.01, 0.01))
    monkeypatch.setattr(sensor_events, "LAST_SEND", 0.3, raising=False)


class Harness(BaseHarness):
    async def __aenter__(self):
        self.answers = []        # queued (status, body) for the events endpoint
        self.posts = []          # accepted and refused event batches
        self.alarm_status = (200, {"status": "ACTIVE"})
        self.polls = 0
        self.hang = 0            # seconds the events endpoint waits
        self.status_hang = 0     # seconds the status endpoint waits
        await super().__aenter__()
        self.hass.config_entries = ConfigEntries(self.hass, {})
        if hasattr(dr, "async_setup"):
            dr.async_setup(self.hass)
        # Together, like Home Assistant does: they wait for each other.
        await asyncio.gather(
            self.hass.config_entries.async_initialize(),
            *(registry.async_load(self.hass) for registry in (ar, cr, dr, er, fr, lr)),
        )
        for entity_id in CLASSES:
            self.set(entity_id, "off")

        @callback
        def record(event):
            self.events.append((event.event_type, dict(event.data)))

        self.hass.bus.async_listen("noonlight_sensor_events", record)
        return self

    async def integration(self, enabled=True, **config):
        """An integration instance with sensor events enabled in its options."""
        n = await super().integration(**config)
        n.async_set_options({"sensor_events": enabled})
        return n

    def add_routes(self, app, env):
        if env == PRODUCTION:
            app.router.add_post(f"/{PLATFORM_V1}/alarms", self.fake.create)
            app.router.add_post(f"/{DISPATCH_PROXY}/alarms", self.fake.create)
            app.router.add_post(f"/{DISPATCH_PROXY}/alarms/{{alarm_id}}/events", self.on_events)
        app.router.add_post(f"/{env}/alarms/{{alarm_id}}/events", self.on_events)
        app.router.add_get(f"/{env}/alarms/{{alarm_id}}/status", self.on_status)

    async def on_events(self, request):
        await asyncio.sleep(self.hang)
        body = await request.json()
        check_events(body)
        self.posts.append((request.path, request.headers["Authorization"], body))
        if not self.fake._auth_ok(request):
            return web.json_response({"code": 401, "message": "Unauthorized"}, status=401)
        status, answer = self.answers.pop(0) if self.answers else (201, None)
        return web.json_response(answer, status=status) if answer else web.Response(status=status)

    async def on_status(self, request):
        self.polls += 1
        await asyncio.sleep(self.status_hang)
        if not self.fake._auth_ok(request):
            return web.json_response({"code": 401, "message": "Unauthorized"}, status=401)
        status, body = self.alarm_status
        return web.json_response(body, status=status)

    def set(self, entity_id, state, **attrs):
        if entity_id in CLASSES:
            attrs = {"device_class": CLASSES[entity_id], "friendly_name": entity_id[14:].replace("_", " ").title(), **attrs}
        self.hass.states.async_set(entity_id, state, attrs)

    async def alarm(self, n, **kwargs):
        assert await n.create_alarm(alarm_types=["police"], alarm_cause="Office Motion",
                                    instructions="Alarm Permit #1", **kwargs)

    def slow_save(self, n, seconds):
        """Let other tasks run while the alarm routes are being saved."""
        save = n._async_save_alarm_routes

        async def slow():
            await asyncio.sleep(seconds)
            return await save()

        n._async_save_alarm_routes = slow

    async def settle(self, seconds=0.15):
        await asyncio.sleep(seconds)

    def sent(self):
        return [(e["event_type"].split(".")[1] + "." + e["event_type"].split(".")[2],
                 e["meta"]["device_name"], e["meta"]["value"]) for _, _, body in self.posts for e in body]

    def sent_at(self, index):
        return dt_util.parse_datetime([e for _, _, body in self.posts for e in body][index]["event_time"])

    def of(self, event_type):
        return [d for t, d in self.events if t == event_type]


def scenario(func):
    """Run an async test body with a harness and an integration instance."""
    def test(tmp_path):
        async def go():
            async with Harness(tmp_path) as h:
                n = await h.integration()
                await func(h, n)
                n.async_stop_reporting()
        run(go())
    test.__name__ = func.__name__
    test.__doc__ = func.__doc__
    return test


# --- the sensor that started the alarm ----------------------------------------

@scenario
async def test_trigger_is_sent_after_the_alarm_with_its_text_kept(h, n):
    h.set(MOTION, "on")
    await h.alarm(n, sensors=[MOTION])
    await h.settle()
    create = [r for r in h.fake.requests if r[0].endswith("/alarms")][-1][2]
    assert create["instructions"] == {"entry": "Alarm cause is Office Motion. Alarm Permit #1"}
    path, auth, body = h.posts[0]
    assert path == f"/{PRODUCTION}/alarms/A1/events" and auth == "Bearer TOKEN1"
    assert abs(h.sent_at(0) - h.hass.states.get(MOTION).last_changed) < timedelta(milliseconds=1)
    assert h.sent() == [("device.activated_alarm", "Office Motion", "detected")]
    assert h.of("noonlight_sensor_events")[0]["success"] is True


@scenario
async def test_door_that_closed_again_is_still_reported_as_open(h, n):
    h.set(DOOR, "on")
    h.set(DOOR, "off")
    await h.settle()
    before = dt_util.utcnow()
    await h.alarm(n, sensors=DOOR)
    await h.settle()
    assert h.sent() == [("device.activated_alarm", "Door", "open")]
    assert h.sent_at(0) >= before - timedelta(milliseconds=1)  # not when it closed


@scenario
async def test_person_request(h, n):
    h.set(DOOR, "on")
    await h.settle()
    before = dt_util.utcnow()
    await h.alarm(n, sensors=[DOOR], triggered_by="person")
    await h.settle()
    assert h.sent() == [("person.activated_alarm", "Door", "open")]
    assert h.sent_at(0) >= before - timedelta(milliseconds=1)  # the request, not the door


@scenario
async def test_sensors_with_the_same_name_are_told_apart(h, n):
    """Noonlight refuses a request with two identical events."""
    windows = ["binary_sensor.window_1", "binary_sensor.window_2"]
    for window in windows:
        h.set(window, "on", device_class="window", friendly_name="Window")
    await h.alarm(n, sensors=windows, triggered_by="person")
    await h.settle()
    assert [event["meta"]["device_id"] for event in h.posts[0][2]] == windows
    assert h.of("noonlight_sensor_events")[0]["success"] is True


@scenario
async def test_carbon_monoxide_is_never_sent_as_something_else(h, n):
    h.set(CO, "on")
    await h.alarm(n, sensors=[CO])
    await h.settle()
    assert not h.posts
    assert len(h.of("noonlight_alarm_created")) == 1


@scenario
async def test_connectivity_trips_when_the_connection_is_lost(h, n):
    h.set(INTERNET, "on")
    await h.alarm(n, sensors=[DOOR], follow_sensors=[INTERNET])
    await h.settle()
    h.set(INTERNET, "off")
    await h.settle()
    await h.alarm(n, sensors=[INTERNET])
    await h.settle()
    assert h.sent() == [("device.activated_alarm", "Door", "open"),     # "on" is not a trip
                        ("device.value_changed", "Internet", "lost"),
                        ("device.activated_alarm", "Internet", "lost")]


def test_name_gets_the_room_and_device_fields(tmp_path, monkeypatch):
    async def go():
        async with Harness(tmp_path) as h:
            area = ar.async_get(h.hass).async_create("Hall")
            entity = SimpleNamespace(area_id=None, device_id="d1")
            device = SimpleNamespace(area_id=area.id, model="Contact 2", manufacturer="ACME")
            monkeypatch.setattr(sensor_events.er, "async_get", lambda hass:
                                SimpleNamespace(async_get={DOOR: entity, MOTION: entity}.get))
            monkeypatch.setattr(sensor_events.dr, "async_get", lambda hass:
                                SimpleNamespace(async_get={"d1": device}.get))
            build = lambda e: sensor_events.build_event(  # noqa: E731
                h.hass, h.hass.states.get(e), sensor_events.EVENT_TYPE_SENSOR, tripped=True,
                when=dt_util.utcnow())["meta"]
            h.set(DOOR, "on")
            h.set(MOTION, "on", friendly_name="Hall Motion")
            assert build(DOOR) == {"attribute": "contact", "value": "open", "device_id": DOOR, "device_name": "Door (Hall)",
                                   "device_model": "Contact 2", "device_manufacturer": "ACME"}
            assert build(MOTION)["device_name"] == "Hall Motion"  # the room is already in the name
            area2 = ar.async_get(h.hass).async_create("Den")
            entity.area_id = area2.id
            h.set(DOOR, "on", friendly_name="Garden Door")
            assert build(DOOR)["device_name"] == "Garden Door (Den)"  # "den" is not a word in it
            entity.device_id = None
            assert build(DOOR)["device_model"] == build(DOOR)["device_manufacturer"] == "Unknown"
    run(go())


# --- following ----------------------------------------------------------------

@scenario
async def test_motion_during_the_entry_delay_is_sent_too(h, n):
    h.set(DOOR, "on")
    h.set(KITCHEN, "on")
    await h.settle()
    await h.alarm(n, sensors=[DOOR], follow_sensors=[DOOR, MOTION, KITCHEN])
    await h.settle()
    assert h.sent() == [("device.activated_alarm", "Door", "open"),
                        ("device.value_changed", "Kitchen Motion", "detected")]
    assert h.sent_at(1) - h.hass.states.get(KITCHEN).last_changed < timedelta(milliseconds=1)


@scenario
async def test_changes_are_followed_without_noise(h, n):
    h.set(DOOR, "on")
    await h.alarm(n, sensors=[DOOR], follow_sensors=[DOOR, MOTION, KITCHEN])
    await h.settle()
    h.posts.clear()
    h.set(MOTION, "on")
    h.set(MOTION, "off")            # motion cleared: noise
    h.set(MOTION, "on")             # repeat within a minute: noise
    h.set(DOOR, "off")
    h.set(SMOKE, "on")              # not followed
    await h.settle(0.3)
    assert h.sent() == [("device.value_changed", "Office Motion", "detected"),
                        ("device.value_changed", "Door", "closed")]


@scenario
async def test_sensor_that_was_unavailable_is_compared_with_its_last_value(h, n):
    h.set(DOOR, "on")
    await h.alarm(n, follow_sensors=[SMOKE, DOOR])
    for entity_id in (SMOKE, DOOR):
        h.set(entity_id, "unavailable")
        h.set(entity_id, "on")      # new for the smoke detector, not for the door
    await h.settle()
    assert h.sent() == [("device.value_changed", "Smoke", "detected")]


@scenario
async def test_sensor_that_was_unavailable_from_the_start(h, n):
    h.set(SMOKE, "unavailable")
    h.set(DOOR, "unavailable")
    await h.alarm(n, follow_sensors=[SMOKE, DOOR])
    await h.settle()
    h.set(SMOKE, "on")
    h.set(DOOR, "off")              # normal: nothing to say
    await h.settle()
    assert h.sent() == [("device.value_changed", "Smoke", "detected")]


@scenario
async def test_change_while_the_alarm_is_being_created_is_sent(h, n):
    h.fake.delay = 0.2              # the token broker takes its time
    alarm = asyncio.create_task(h.alarm(n, sensors=[MOTION], follow_sensors=[DOOR]))
    await h.settle(0.1)
    h.set(DOOR, "on")
    await alarm
    await h.settle()
    assert h.sent() == [("device.activated_alarm", "Office Motion", "detected"),
                        ("device.value_changed", "Door", "open")]
    assert abs(h.sent_at(1) - h.hass.states.get(DOOR).last_changed) < timedelta(milliseconds=1)


@scenario
async def test_trigger_door_that_closed_again_does_not_stay_open(h, n):
    h.set(DOOR, "on")
    h.set(DOOR, "off")
    await h.alarm(n, sensors=[DOOR], follow_sensors=[DOOR])
    await h.settle()
    assert h.sent() == [("device.activated_alarm", "Door", "open"),
                        ("device.value_changed", "Door", "closed")]
    assert h.sent_at(0) < h.sent_at(1)


@scenario
async def test_motion_that_started_the_alarm_is_not_repeated_at_once(h, n):
    h.set(MOTION, "on")
    await h.alarm(n, sensors=[MOTION], follow_sensors=[MOTION])
    h.set(MOTION, "off")
    h.set(MOTION, "on")
    await h.settle()
    assert h.sent() == [("device.activated_alarm", "Office Motion", "detected")]


@scenario
async def test_alarm_is_announced_before_its_sensor_events(h, n):
    n.config = {**n.config, "name2": "Second", "phone2": "15555550101"}
    h.answers = [(400, {"code": 400, "key": "alarm_canceled", "message": "Bad Request"})]
    post = noonlight.NoonlightClient._post

    async def slow(self, path, *args, **kwargs):
        if path.endswith("/people"):
            await asyncio.sleep(0.3)
        return await post(self, path, *args, **kwargs)

    with patch.object(noonlight.NoonlightClient, "_post", slow):
        await h.alarm(n, sensors=[DOOR])
        await h.settle()
    order = [event for event, _ in h.events]
    assert order[-3:] == ["noonlight_alarm_created", "noonlight_sensor_events", "noonlight_alarm_canceled"]


@scenario
async def test_open_window_at_the_start_is_not_reported_as_new(h, n):
    """Its last_changed is recent after a restart, although nothing happened."""
    h.set(DOOR, "on")
    await h.alarm(n, sensors=[MOTION], follow_sensors=[DOOR])
    await h.settle()
    assert h.sent() == [("device.activated_alarm", "Office Motion", "detected")]


@scenario
async def test_last_state_of_a_door_is_always_sent(h, n):
    await h.alarm(n, follow_sensors=[DOOR])
    for state in ("on", "off", "on"):
        h.set(DOOR, state)
        await h.settle(0.002)
    await h.settle()
    assert [value for _, _, value in h.sent()] == ["open", "closed", "open"]


def test_flapping_sensor_is_limited_and_logged_once(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(sensor_events, "MAX_CHANGES_PER_SENSOR", 4)

    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration()
            await h.alarm(n, follow_sensors=[DOOR, SMOKE])
            for _ in range(5):
                h.set(DOOR, "on")
                await h.settle(0.002)
                h.set(DOOR, "off")
                await h.settle(0.002)
            h.set(SMOKE, "on")
            await h.settle()
            assert [name for _, name, _ in h.sent()] == ["Door"] * 4 + ["Smoke"]
            assert caplog.text.count("changes too often") == 1
            n.async_stop_reporting()
    run(go())


@pytest.mark.parametrize("panel", [PANEL, PANEL.upper(), [PANEL]])
def test_disarming_stops_the_sensors_but_not_the_status(tmp_path, panel):
    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration()
            await disarm(h, n, panel)
            n.async_stop_reporting()
    run(go())


async def disarm(h, n, panel):
    h.set(PANEL, "triggered")
    h.set(MOTION, "on")
    await h.alarm(n, sensors=[MOTION], follow_sensors=[DOOR], alarm_panel=panel)
    await h.settle()
    h.set(PANEL, "disarmed")
    await h.settle(0)
    h.set(DOOR, "on")               # the owner walks in
    h.set(PANEL, "armed_away")
    h.set(DOOR, "off")
    polls = h.polls
    await h.settle(0.5)
    assert len(h.sent()) == 1 and h.polls > polls
    assert not h.of("noonlight_alarm_canceled")


@scenario
async def test_nothing_is_followed_when_the_panel_is_already_disarmed(h, n):
    h.set(PANEL, "disarmed")
    h.set(KITCHEN, "on")
    await h.alarm(n, follow_sensors=[DOOR, KITCHEN], alarm_panel=PANEL)
    await h.settle()
    h.set(DOOR, "on")
    await h.settle()
    assert not h.posts


@scenario
async def test_following_ends_with_the_time(h, n):
    await h.alarm(n, follow_sensors=[DOOR], follow_minutes=0.2 / 60)
    await h.settle(0.4)
    assert not n._reporting
    h.set(DOOR, "on")
    await h.settle()
    assert not h.posts


@scenario
async def test_more_than_25_changes_are_split(h, n):
    names = [f"binary_sensor.window_{i}" for i in range(30)]
    for name in names:
        h.set(name, "off", device_class="window")
    await h.alarm(n, follow_sensors=names)
    await h.settle(0.05)
    for name in names:
        h.set(name, "on", device_class="window")
    await h.settle(0.3)
    assert [len(p[2]) for p in h.posts] == [25, 5]


# --- the end of the alarm -----------------------------------------------------

@scenario
async def test_noonlight_cancel_is_noticed_once(h, n):
    await h.alarm(n, sensors=[DOOR])
    h.alarm_status = (200, {"status": "CANCELED"})
    await h.settle(0.6)
    canceled = h.of("noonlight_alarm_canceled")
    assert len(canceled) == 1 and canceled[0]["source"] == "noonlight"
    assert canceled[0]["environment"] == "production" and not n._reporting


@scenario
async def test_cancel_found_by_both_sides_is_announced_once(h, n):
    """The status check finds the cancel while cancel_alarm waits for its answer."""
    await h.alarm(n, sensors=[DOOR])
    h.slow_save(n, 0.5)
    h.fake.delay = 0.4
    h.alarm_status = (200, {"status": "CANCELED"})
    cancel = asyncio.create_task(n.cancel_alarm(alarm_id="A1"))
    await h.settle(0.3)
    assert h.polls == 1 and not cancel.done()
    assert await cancel
    await h.settle(0.6)
    assert len(h.of("noonlight_alarm_canceled")) == 1 and not n._reporting


@scenario
async def test_own_cancel_stops_reporting(h, n):
    await h.alarm(n, sensors=[DOOR], follow_sensors=[MOTION])
    await h.settle()
    h.posts.clear()
    assert await n.cancel_alarm(alarm_id="A1")
    h.alarm_status = (200, {"status": "CANCELED"})
    h.set(MOTION, "on")
    await h.settle(0.4)
    assert not h.posts and not n._reporting
    assert [c["source"] for c in h.of("noonlight_alarm_canceled")] == ["home_assistant"]


@scenario
async def test_failed_own_cancel_keeps_reporting(h, n):
    await h.alarm(n, sensors=[DOOR], follow_sensors=[MOTION])
    await h.settle()
    assert not await n.cancel_alarm(alarm_id="A1", pin="9999")
    h.posts.clear()
    h.set(MOTION, "on")
    await h.settle()
    assert h.sent() == [("device.value_changed", "Office Motion", "detected")]


@scenario
async def test_event_refused_because_the_alarm_was_canceled(h, n):
    h.answers = [(400, {"code": 400, "key": "alarm_canceled", "message": "Bad Request"})]
    h.alarm_status = (200, {"status": "CANCELED"})
    await h.alarm(n, sensors=[DOOR], follow_sensors=[MOTION])
    await h.settle()
    assert len(h.posts) == 1 and not n._reporting
    assert len(h.of("noonlight_alarm_canceled")) == 1


@scenario
async def test_refused_event_is_enough_to_know_that_the_alarm_is_canceled(h, n):
    h.answers = [(400, {"code": 400, "key": "alarm_canceled", "message": "Bad Request"})]
    h.alarm_status = (500, {"message": "x"})
    await h.alarm(n, sensors=[DOOR], follow_sensors=[MOTION])
    await h.settle(0.5)
    assert [c["source"] for c in h.of("noonlight_alarm_canceled")] == ["noonlight"]


@scenario
async def test_canceling_an_alarm_noonlight_canceled_is_no_failure(h, n):
    h.alarm_status = (200, {"status": "CANCELED"})
    await h.alarm(n, sensors=[DOOR])
    await h.settle(0.5)
    requests = len(h.fake.requests)
    assert await n.cancel_alarm(alarm_id="A1")
    assert len(h.fake.requests) == requests
    assert not h.of("noonlight_alarm_failed") and len(h.of("noonlight_alarm_canceled")) == 1


@scenario
async def test_status_that_may_not_be_read_only_stops_polling(h, n):
    h.alarm_status = (403, {"message": "Forbidden"})
    await h.alarm(n, follow_sensors=[DOOR])
    await h.settle(0.7)
    assert h.polls == 1
    h.set(DOOR, "on")
    await h.settle()
    assert h.sent() == [("device.value_changed", "Door", "open")]


# --- failures never touch the alarm -------------------------------------------

@scenario
async def test_server_errors_are_retried(h, n):
    h.answers = [(500, {"message": "x"}), (429, {"message": "x"})]
    await h.alarm(n, sensors=[DOOR])
    await h.settle()
    assert len(h.posts) == 3
    assert [e["success"] for e in h.of("noonlight_sensor_events")] == [True]


@scenario
async def test_refused_events_are_reported_and_not_repeated(h, n):
    h.answers = [(400, {"code": 400, "key": "invalid_payload", "details": "bad"})]
    await h.alarm(n, sensors=[DOOR], follow_sensors=[MOTION])
    await h.settle()
    result = h.of("noonlight_sensor_events")
    assert len(h.posts) == 1 and result[0]["success"] is False and "invalid_payload" in result[0]["error"]
    assert not h.of("noonlight_alarm_failed")
    h.set(MOTION, "on")             # still following
    await h.settle()
    assert len(h.posts) == 2


@scenario
async def test_expired_token_is_renewed_once(h, n):
    await h.alarm(n, follow_sensors=[DOOR])
    h.fake.valid_tokens.discard("TOKEN1")
    h.set(DOOR, "on")
    await h.settle(0.3)
    assert [p[1] for p in h.posts] == ["Bearer TOKEN1", "Bearer TOKEN2"]


@scenario
async def test_status_check_renews_an_expired_token_too(h, n):
    await h.alarm(n, follow_sensors=[DOOR])
    h.fake.valid_tokens.discard("TOKEN1")
    h.alarm_status = (200, {"status": "CANCELED"})
    await h.settle(0.6)
    assert h.fake.issued == 2
    assert [c["source"] for c in h.of("noonlight_alarm_canceled")] == ["noonlight"]


@scenario
async def test_token_that_stays_refused_is_not_renewed_forever(h, n):
    h.fake._auth_ok = lambda request: not request.path.endswith(("/events", "/status"))
    await h.alarm(n, sensors=[DOOR], follow_sensors=[MOTION])
    h.set(MOTION, "on")
    await h.settle(0.7)
    assert h.fake.issued == 2 and h.polls == 1
    assert [e["success"] for e in h.of("noonlight_sensor_events")] == [False, False]
    assert not h.of("noonlight_alarm_failed")


@scenario
async def test_broker_that_is_down_for_a_moment_does_not_end_the_reporting(h, n):
    await h.alarm(n, follow_sensors=[DOOR])
    h.fake.valid_tokens.discard("TOKEN1")
    route = n._alarm_routes["A1"]
    broker, route["token_endpoint"] = route["token_endpoint"], f"{h.base}/no-such-endpoint"
    h.set(DOOR, "on")
    await h.settle(0.3)
    route["token_endpoint"] = broker
    h.set(DOOR, "off")
    await h.settle(0.3)
    assert [e["success"] for e in h.of("noonlight_sensor_events")] == [False, True]
    assert h.posts[-1][1] == "Bearer TOKEN2"


@scenario
async def test_renewal_for_one_alarm_never_changes_the_token_of_the_next(h, n):
    """A sandbox alarm may be created while a production token is renewed."""
    await h.alarm(n, follow_sensors=[DOOR])
    n.config = {**n.config, "name2": "Second", "phone2": "15555550101"}
    h.slow_save(n, 0.5)
    test = asyncio.create_task(h.alarm(n, api_endpoint_override=h.url(SANDBOX), server_token_override="SBTOKEN"))
    async with asyncio.timeout(5):
        while h.fake.alarms < 2:
            await asyncio.sleep(0.01)
    h.fake.valid_tokens.discard("TOKEN1")
    h.set(DOOR, "on")
    await h.settle(0.3)
    assert h.posts[-1][1] == "Bearer TOKEN2" and not test.done()
    await test
    people = [(path, token) for path, token, _ in h.fake.requests if path.endswith("/people")]
    assert [(SANDBOX in path, token) for path, token in people] == [(True, "Bearer SBTOKEN")]


@scenario
async def test_endpoint_without_sensor_events_says_so(h, n):
    await h.alarm(n, sensors=[DOOR], api_endpoint_override=h.url(PLATFORM_V1))
    await h.settle()
    result = h.of("noonlight_sensor_events")
    assert len(result) == 1 and result[0]["success"] is False and "Dispatch API" in result[0]["error"]
    assert len(h.of("noonlight_alarm_created")) == 1 and not n._reporting


@scenario
async def test_alarms_at_the_same_time_keep_their_own_sensors(h, n):
    h.slow_save(n, 0.1)
    await asyncio.gather(h.alarm(n, sensors=[DOOR]), h.alarm(n, sensors=[SMOKE]))
    await h.settle()
    assert sorted(path.split("/")[-2] for path, _, _ in h.posts) == ["A1", "A2"]


@scenario
async def test_sandbox_token_is_never_replaced(h, n):
    assert await n.create_alarm(alarm_types=["police"], api_endpoint_override=h.url(SANDBOX),
                                server_token_override="SBTOKEN", follow_sensors=[DOOR])
    h.fake.valid_tokens.discard("SBTOKEN")
    h.set(DOOR, "on")
    await h.settle(0.3)
    assert [p[1] for p in h.posts] == ["Bearer SBTOKEN"] and h.fake.issued == 0


@pytest.mark.parametrize("kwargs", [
    {"sensors": 5}, {"sensors": ["binary_sensor.gone", None]}, {"sensors": {DOOR: "open"}},
    {"sensors": "", "follow_sensors": []}, {"sensors": [DOOR], "follow_minutes": "soon"},
    {"follow_sensors": [DOOR], "alarm_panel": "alarm_control_panel.gone"},
])
def test_odd_input_never_stops_the_alarm(tmp_path, kwargs):
    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration()
            await h.alarm(n, **kwargs)
            await h.settle()
            assert len(h.of("noonlight_alarm_created")) == 1
            n.async_stop_reporting()
    run(go())


@pytest.mark.parametrize("kwargs", [{"alarm_panel": 5}, {"follow_sensors": 5}, {"follow_minutes": "soon"}])
def test_bad_extra_fields_do_not_lose_the_trigger(tmp_path, kwargs):
    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration()
            await h.alarm(n, **{"sensors": [DOOR], "follow_sensors": [MOTION], **kwargs})
            await h.settle()
            assert h.sent() == [("device.activated_alarm", "Door", "open")]
            n.async_stop_reporting()
    run(go())


@scenario
async def test_without_sensors_nothing_changes(h, n):
    await h.alarm(n)
    await h.settle(0.3)
    assert not h.posts and not h.polls and not n._reporting


# --- review round 1: opt-in, lifecycle, reliability -----------------------------

@pytest.mark.parametrize("options", [None, {}, {"sensor_events": False}])
def test_disabled_by_default_nothing_is_watched_sent_or_polled(tmp_path, options):
    """Existing installations have no options: their alarms work as before."""
    async def go():
        async with Harness(tmp_path) as h:
            n = await BaseHarness.integration(h) if options is None else await h.integration()
            if options is not None:
                n.async_set_options(options)
            listeners = h.hass.bus.async_listeners().get("state_changed", 0)
            h.set(DOOR, "on")
            await h.alarm(n, sensors=[DOOR], follow_sensors=[MOTION], alarm_panel=PANEL)
            assert h.hass.bus.async_listeners().get("state_changed", 0) == listeners
            h.set(MOTION, "on")
            await h.settle(0.5)
            assert len(h.of("noonlight_alarm_created")) == 1
            assert not h.posts and not h.polls and not n._reporting
            result = h.of("noonlight_sensor_events")
            assert len(result) == 1 and not result[0]["success"] and "disabled" in result[0]["error"]
    run(go())


@scenario
async def test_turning_the_option_off_stops_reporting_at_once(h, n):
    await h.alarm(n, follow_sensors=[DOOR])
    await h.settle(0.3)
    assert n._reporting and h.polls
    n.async_set_options({"sensor_events": False})
    await h.settle(0)
    polls = h.polls
    h.set(DOOR, "on")
    await h.settle(0.5)
    assert not n._reporting and h.polls == polls and not h.posts


@scenario
async def test_door_that_opens_and_closes_while_the_alarm_is_being_created(h, n):
    h.fake.delay = 0.2              # the token broker takes its time
    alarm = asyncio.create_task(h.alarm(n, sensors=[MOTION], follow_sensors=[DOOR]))
    await h.settle(0.05)
    h.set(DOOR, "on")
    await h.settle(0.05)
    h.set(DOOR, "off")              # back as it was before the alarm request
    await alarm
    await h.settle()
    assert h.sent() == [("device.activated_alarm", "Office Motion", "detected"),
                        ("device.value_changed", "Door", "open"),
                        ("device.value_changed", "Door", "closed")]
    assert h.sent_at(1) < h.sent_at(2)


@scenario
async def test_failed_alarm_leaves_no_listener(h, n):
    listeners = h.hass.bus.async_listeners().get("state_changed", 0)
    h.fake.valid_tokens.clear()
    await n.create_alarm(alarm_types=["police"], api_endpoint_override=h.url(SANDBOX),
                         follow_sensors=[DOOR])   # no sandbox token: refused before any request
    assert not h.of("noonlight_alarm_created")
    assert h.hass.bus.async_listeners().get("state_changed", 0) == listeners


@scenario
async def test_reporting_never_outlasts_follow_minutes(h, n):
    """A server that hangs must not stretch the following time (here 0.5 s)."""
    h.hang = 3
    loop = asyncio.get_running_loop()
    start = loop.time()
    await h.alarm(n, follow_sensors=[DOOR], follow_minutes=0.5 / 60)
    await h.settle(0.1)
    h.set(DOOR, "on")
    while n._reporting and loop.time() - start < 5:
        await asyncio.sleep(0.05)
    assert not n._reporting and loop.time() - start < 1.5
    result = h.of("noonlight_sensor_events")
    assert len(result) == 1 and not result[0]["success"] and "time is up" in result[0]["error"]


@scenario
async def test_unexpected_error_in_an_upload_is_reported(h, n):
    async def broken(*args, **kwargs):
        raise RuntimeError("boom")
    h.set(DOOR, "on")
    original = sensor_events.SensorEventReporter._request
    sensor_events.SensorEventReporter._request = broken
    try:
        await h.alarm(n, sensors=[DOOR])
        await h.settle()
    finally:
        sensor_events.SensorEventReporter._request = original
    result = h.of("noonlight_sensor_events")
    assert len(result) == 1 and not result[0]["success"] and "RuntimeError" in result[0]["error"]
    assert result[0]["events"] == [{"event_type": "alarm.device.activated_alarm",
                                    "device_name": "Door", "value": "open"}]


@scenario
async def test_unexpected_error_outside_an_upload_is_reported(h, n):
    def broken(*args, **kwargs):
        raise RuntimeError("boom")
    original = sensor_events.SensorEventReporter._trigger_events
    sensor_events.SensorEventReporter._trigger_events = broken
    try:
        await h.alarm(n, sensors=[DOOR])
        await h.settle()
    finally:
        sensor_events.SensorEventReporter._trigger_events = original
    result = h.of("noonlight_sensor_events")
    assert len(result) == 1 and not result[0]["success"] and "RuntimeError" in result[0]["error"]
    assert len(h.of("noonlight_alarm_created")) == 1


@pytest.mark.parametrize("url, dispatch", [
    ("https://api.noonlight.com/dispatch/v1", True),
    ("https://api-sandbox.noonlight.com/dispatch/v1/", True),
    ("https://api.noonlight.com/platform/v1", False),
    ("https://dispatch.example.com/platform/v1", False),
    ("https://api.noonlight.com/platform/v1?dispatch", False),
    ("https://api.noonlight.com/dispatch/v1/extra", False),
    ("api.noonlight.com/dispatch/v1", False),
])
def test_dispatch_endpoint_is_recognised_by_its_path(url, dispatch):
    assert sensor_events.is_dispatch_endpoint(url) is dispatch


@scenario
async def test_platform_api_with_dispatch_in_its_name_gets_no_events(h, n):
    await h.alarm(n, sensors=[DOOR], api_endpoint_override=h.url(DISPATCH_PROXY))
    await h.settle()
    assert len(h.of("noonlight_alarm_created")) == 1
    result = h.of("noonlight_sensor_events")
    assert not h.posts and len(result) == 1 and "Dispatch API" in result[0]["error"]


@pytest.mark.parametrize("device_class", ["presence", "moving"])
def test_presence_and_moving_are_not_sent_as_motion(tmp_path, device_class):
    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration()
            h.hass.states.async_set("binary_sensor.phone", "on", {"device_class": device_class})
            await h.alarm(n, sensors=["binary_sensor.phone", DOOR])
            await h.settle()
            assert h.sent() == [("device.activated_alarm", "Door", "open")]
            n.async_stop_reporting()
    run(go())


# --- nothing seen in time is lost -------------------------------------------------

@scenario
async def test_change_in_the_last_moment_is_still_sent(h, n):
    sensor_events.BATCH_DELAY = 2                   # longer than the time left (see fast)
    await h.alarm(n, follow_sensors=[DOOR], follow_minutes=1 / 60)
    await h.settle(0.5)
    h.set(DOOR, "on")
    await h.settle(1)
    assert h.sent() == [("device.value_changed", "Door", "open")] and not n._reporting
    assert [r["success"] for r in h.of("noonlight_sensor_events")] == [True]


@scenario
async def test_changes_are_not_lost_when_the_trigger_takes_all_the_time(h, n):
    h.hang = 1.2
    h.set(MOTION, "on")
    await h.alarm(n, sensors=[MOTION], follow_sensors=[DOOR, SMOKE], follow_minutes=0.8 / 60)
    await h.settle(0.3)
    h.set(DOOR, "on")                               # in time
    h.hang = 0                                      # for the next request
    await h.settle(1.4)
    assert h.sent() == [("device.activated_alarm", "Office Motion", "detected"),
                        ("device.value_changed", "Door", "open")]
    assert not n._reporting


@scenario
async def test_changes_that_cannot_be_sent_in_time_are_reported(h, n):
    h.hang = 3
    await h.alarm(n, follow_sensors=[DOOR, SMOKE], follow_minutes=1 / 60)
    await h.settle(0.1)
    h.set(DOOR, "on")
    await h.settle(0.3)                             # the door's request hangs
    h.set(SMOKE, "on")
    await h.settle(1.3)
    results = h.of("noonlight_sensor_events")
    assert not n._reporting and not any(r["success"] for r in results)
    assert [e["device_name"] for r in results for e in r["events"]] == ["Door", "Smoke"]


@scenario
async def test_trigger_keeps_its_time_when_it_changes_during_creation(h, n):
    h.set(DOOR, "on")
    opened = h.hass.states.get(DOOR).last_changed
    await h.settle(0.05)
    h.fake.delay = 0.2
    alarm = asyncio.create_task(h.alarm(n, sensors=[DOOR], follow_sensors=[DOOR]))
    for state in ("off", "on"):
        await h.settle(0.05)
        h.set(DOOR, state)
    await alarm
    await h.settle()
    assert [value for _, _, value in h.sent()] == ["open", "closed", "open"]
    assert abs(h.sent_at(0) - opened) < timedelta(milliseconds=1)
    assert h.sent_at(0) < h.sent_at(1) < h.sent_at(2)


@scenario
async def test_motion_that_clears_while_the_alarm_is_being_created(h, n):
    h.set(KITCHEN, "on")
    seen = h.hass.states.get(KITCHEN).last_changed
    h.fake.delay = 0.2
    alarm = asyncio.create_task(h.alarm(n, follow_sensors=[KITCHEN]))
    await h.settle(0.05)
    h.set(KITCHEN, "off")
    await alarm
    await h.settle()
    assert h.sent() == [("device.value_changed", "Kitchen Motion", "detected")]
    assert abs(h.sent_at(0) - seen) < timedelta(milliseconds=1)


@scenario
async def test_only_changes_before_a_disarm_during_creation_are_sent(h, n):
    h.set(PANEL, "triggered")
    h.fake.delay = 0.2
    alarm = asyncio.create_task(h.alarm(n, follow_sensors=[DOOR, SMOKE], alarm_panel=PANEL))
    await h.settle(0.05)
    h.set(DOOR, "on")
    h.set(PANEL, "disarmed")
    h.set(DOOR, "off")                              # the owner is there
    h.set(SMOKE, "on")
    await alarm
    await h.settle()
    assert h.sent() == [("device.value_changed", "Door", "open")]


# --- every reason not to report is reported ---------------------------------------

@scenario
async def test_option_switched_on_while_the_alarm_is_being_created(h, n):
    n.async_set_options({"sensor_events": False})
    h.fake.delay = 0.2
    alarm = asyncio.create_task(h.alarm(n, sensors=[DOOR]))
    await h.settle(0.05)
    n.async_set_options({"sensor_events": True})
    await alarm
    await h.settle()
    result = h.of("noonlight_sensor_events")
    assert not h.posts and len(result) == 1 and "not recorded" in result[0]["error"]


@scenario
async def test_alarm_without_a_recorded_route(h, n):
    async def not_recorded(*args, **kwargs):
        return False
    n._async_remember_alarm_route = not_recorded
    await h.alarm(n, sensors=[DOOR])
    await h.settle()
    result = h.of("noonlight_sensor_events")
    assert not h.posts and len(result) == 1 and "could not be recorded" in result[0]["error"]
    assert len(h.of("noonlight_alarm_created")) == 1


def test_broken_recorder_never_stops_the_alarm(tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("boom")
    monkeypatch.setattr("custom_components.noonlight.SensorRecorder", broken)

    async def go():
        async with Harness(tmp_path) as h:
            n = await h.integration()
            await h.alarm(n, sensors=[DOOR])
            await h.settle()
            assert len(h.of("noonlight_alarm_created")) == 1
            assert [r["success"] for r in h.of("noonlight_sensor_events")] == [False]
    run(go())


# --- the exact limits of following ------------------------------------------------

@scenario
async def test_change_after_the_time_is_never_sent(h, n):
    h.hang = 0.4                                    # the trigger outlasts the following time
    await h.alarm(n, sensors=[MOTION], follow_sensors=[DOOR], follow_minutes=0.1 / 60)
    await h.settle(0.25)
    h.set(DOOR, "on")                               # too late, while the request still runs
    h.hang = 0
    await h.settle(0.5)
    assert h.sent() == [("device.activated_alarm", "Office Motion", "detected")]
    assert not n._reporting


@scenario
async def test_panel_that_is_triggered_together_with_the_alarm(h, n):
    """A panic button: the panel is still disarmed when the alarm is requested."""
    h.set(PANEL, "disarmed")
    h.fake.delay = 0.2
    alarm = asyncio.create_task(h.alarm(n, follow_sensors=[DOOR], alarm_panel=PANEL))
    await h.settle(0.05)
    h.set(DOOR, "on")                               # before the panel knows
    for state in ("unavailable", "disarmed", "triggered"):
        h.set(PANEL, state)
    await alarm
    await h.settle()
    assert h.sent() == [("device.value_changed", "Door", "open")]
    h.set(PANEL, "disarmed")
    h.set(PANEL, "armed_away")
    h.set(DOOR, "off")
    await h.settle()
    assert len(h.sent()) == 1


@scenario
async def test_panel_dropout_is_not_a_disarm_and_a_disarm_after_it_is(h, n):
    h.set(PANEL, "disarmed")
    await h.alarm(n, follow_sensors=[DOOR], alarm_panel=PANEL)
    h.set(PANEL, "unavailable")
    h.set(DOOR, "on")
    await h.settle()
    assert not h.posts                              # disarmed: nothing is followed
    h.set(PANEL, "triggered")
    await h.alarm(n, follow_sensors=[DOOR], alarm_panel=PANEL)
    h.set(PANEL, "unavailable")
    h.set(DOOR, "off")
    await h.settle()
    h.set(PANEL, "disarmed")
    h.set(DOOR, "on")
    await h.settle()
    assert [value for _, _, value in h.sent()] == ["closed"]


@scenario
async def test_motion_counts_after_the_clock_was_set_back(h, n):
    ahead = dt_util.utcnow().timestamp() + 600
    attrs = {"device_class": "motion", "friendly_name": "Kitchen Motion"}
    h.hass.states.async_set(KITCHEN, "on", attrs, timestamp=ahead)
    await h.alarm(n, follow_sensors=[KITCHEN])
    h.set(KITCHEN, "off")
    h.set(KITCHEN, "on")
    await h.settle()
    assert len(h.sent()) == 2


@scenario
async def test_motion_again_while_the_alarm_is_being_created(h, n):
    h.hass.states.async_set(KITCHEN, "on", {"device_class": "motion", "friendly_name": "Kitchen Motion"},
                            timestamp=dt_util.utcnow().timestamp() - 1200)   # on for 20 minutes
    h.fake.delay = 0.2
    alarm = asyncio.create_task(h.alarm(n, follow_sensors=[KITCHEN]))
    await h.settle(0.05)
    h.set(KITCHEN, "off")
    h.set(KITCHEN, "on")
    again = h.hass.states.get(KITCHEN).last_changed
    await alarm
    await h.settle()
    assert len(h.sent()) == 2 and h.sent_at(1) - h.sent_at(0) > timedelta(minutes=19)
    assert abs(h.sent_at(1) - again) < timedelta(milliseconds=1)


@scenario
async def test_status_check_that_hangs_leaves_time_for_the_last_changes(h, n):
    h.status_hang = 3
    await h.alarm(n, follow_sensors=[DOOR], follow_minutes=1 / 60)
    while not h.polls:
        await h.settle(0.02)
    h.set(DOOR, "on")                               # the check still waits for its answer
    await h.settle(1.2)
    assert h.sent() == [("device.value_changed", "Door", "open")] and not n._reporting


@scenario
async def test_trigger_that_disappears_while_the_alarm_is_being_created(h, n):
    h.set(DOOR, "on")
    h.fake.delay = 0.2
    alarm = asyncio.create_task(h.alarm(n, sensors=[DOOR]))
    await h.settle(0.05)
    h.hass.states.async_remove(DOOR)
    await alarm
    await h.settle()
    assert h.sent() == [("device.activated_alarm", "Door", "open")]


@scenario
async def test_closed_trigger_door_is_sent_as_closed_despite_a_disarm(h, n):
    h.set(DOOR, "on")
    h.set(DOOR, "off")                              # during the entry delay
    h.set(PANEL, "triggered")
    h.fake.delay = 0.2
    alarm = asyncio.create_task(h.alarm(n, sensors=[DOOR], follow_sensors=[DOOR], alarm_panel=PANEL))
    await h.settle(0.05)
    h.set(PANEL, "disarmed")
    await alarm
    await h.settle()
    assert [value for _, _, value in h.sent()] == ["open", "closed"]
    assert h.sent_at(0) < h.sent_at(1)
